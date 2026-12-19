import logging
import os
import threading
import uuid
from datetime import datetime, timezone

import pika
from psycopg.types.json import Jsonb

from common.database import (
    get_connection,
    validate_schema,
)

from common.messaging import (
    rabbitmq_parameters,
    declare_queues,
    publish_event,
)


logger = logging.getLogger(__name__)

RELAY_INTERVAL = float(
    os.getenv("RELAY_INTERVAL", "0.3")
)


def add_to_outbox(
    cursor,
    schema: str,
    routing_key: str,
    event_type: str,
    job_id: str,
    data: dict | None = None,
) -> dict:
    """
    Добавляет событие в outbox в рамках
    уже открытой бизнес-транзакции.
    """

    validate_schema(schema)

    event_id = str(uuid.uuid4())

    event = {
        "eventId": event_id,
        "event": event_type,
        "id": str(job_id),
        "createdAt": datetime.now(
            timezone.utc
        ).isoformat(),
    }

    if data:
        event.update(data)

    cursor.execute(
        f"""
        INSERT INTO {schema}.outbox (
            id,
            event_type,
            routing_key,
            payload
        )
        VALUES (%s, %s, %s, %s)
        """,
        (
            event_id,
            event_type,
            routing_key,
            Jsonb(event),
        ),
    )

    logger.info(
        "Outbox event created: %s, jobId=%s",
        event_type,
        job_id,
    )

    return event


def relay_once(
    schema: str,
    publisher,
    after_publish=None,
    event_id: str | None = None,
) -> bool:
    """
    Публикует одно необработанное событие.

    after_publish используется для тестирования
    падения после publish, но до отметки в БД.

    event_id позволяет тесту выбрать конкретную запись.
    """

    validate_schema(schema)

    with get_connection() as connection:
        with connection.cursor() as cursor:

            query = f"""
                SELECT id, routing_key, payload
                FROM {schema}.outbox
                WHERE published_at IS NULL
            """

            params = ()

            if event_id is not None:
                query += " AND id = %s"
                params = (event_id,)

            query += """
                ORDER BY created_at, id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            """

            cursor.execute(query, params)

            row = cursor.fetchone()

            if row is None:
                return False

            # Публикация с подтверждением RabbitMQ.
            publisher(
                row["routing_key"],
                row["payload"],
            )

            # Точка имитации сбоя для теста.
            if after_publish is not None:
                after_publish()

            # Отметка только после успешной публикации.
            cursor.execute(
                f"""
                UPDATE {schema}.outbox
                SET published_at = NOW()
                WHERE id = %s
                """,
                (row["id"],),
            )

            logger.info(
                "Outbox event marked as published: %s",
                row["id"],
            )

    return True


def relay_forever(
    schema: str,
    stop_event: threading.Event,
):
    while not stop_event.is_set():
        connection = None

        try:
            connection = pika.BlockingConnection(
                rabbitmq_parameters()
            )

            channel = connection.channel()

            declare_queues(channel)

            # Включаем подтверждения публикации.
            channel.confirm_delivery()

            logger.info(
                "Outbox relay started: %s",
                schema,
            )

            def publisher(routing_key, event):
                publish_event(
                    channel,
                    routing_key,
                    event,
                )

            while not stop_event.is_set():
                published = relay_once(
                    schema,
                    publisher,
                )

                if not published:
                    connection.process_data_events(
                        time_limit=RELAY_INTERVAL
                    )

        except Exception:
            logger.exception(
                "Outbox relay failed: %s",
                schema,
            )

            stop_event.wait(3)

        finally:
            if connection and connection.is_open:
                try:
                    connection.close()
                except Exception:
                    logger.exception(
                        "Relay connection closing failed"
                    )