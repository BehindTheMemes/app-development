import json
import unittest
import uuid

from datetime import datetime, timezone
from unittest.mock import patch

import pika

from app.handlers import handle_result

from worker import handle_task

from common.database import get_connection

from common.messaging import (
    rabbitmq_parameters,
    publish_event,
)

from common.outbox import (
    add_to_outbox,
    relay_once,
)


class DeliveryTests(unittest.TestCase):

    def setUp(self):
        self.job_id = str(uuid.uuid4())

        with get_connection() as connection:
            with connection.cursor() as cursor:

                cursor.execute(
                    """
                    INSERT INTO service_a.jobs (
                        id,
                        topic,
                        status
                    )
                    VALUES (%s, %s, 'ACCEPTED')
                    """,
                    (
                        self.job_id,
                        "Test report",
                    ),
                )

    def tearDown(self):
        with get_connection() as connection:
            with connection.cursor() as cursor:

                for schema in ("service_a", "service_b"):

                    cursor.execute(
                        f"""
                        DELETE FROM {schema}.processed
                        WHERE job_id = %s
                        """,
                        (self.job_id,),
                    )

                    cursor.execute(
                        f"""
                        DELETE FROM {schema}.outbox
                        WHERE payload ->> 'id' = %s
                        """,
                        (self.job_id,),
                    )

                cursor.execute(
                    """
                    DELETE FROM service_b.reports
                    WHERE job_id = %s
                    """,
                    (self.job_id,),
                )

                cursor.execute(
                    """
                    DELETE FROM service_a.jobs
                    WHERE id = %s
                    """,
                    (self.job_id,),
                )

    def fetch_one(self, query, params):
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, params)
                return cursor.fetchone()

    def completed_event(self):
        return {
            "eventId": str(uuid.uuid4()),
            "event": "JobCompleted",
            "id": self.job_id,
            "result": "Test report completed",
            "completedAt": datetime.now(
                timezone.utc
            ).isoformat(),
        }

    def accepted_event(self):
        return {
            "eventId": str(uuid.uuid4()),
            "event": "JobAccepted",
            "id": self.job_id,
            "topic": "Test report",
        }

    def test_duplicate_job_completed(self):
        """
        Уровень 1.
        Один JobCompleted доставлен в A дважды.
        """

        event = self.completed_event()

        first = handle_result(event)

        before = self.fetch_one(
            """
            SELECT status, result, completed_at
            FROM service_a.jobs
            WHERE id = %s
            """,
            (self.job_id,),
        )

        second = handle_result(event)

        after = self.fetch_one(
            """
            SELECT status, result, completed_at
            FROM service_a.jobs
            WHERE id = %s
            """,
            (self.job_id,),
        )

        self.assertTrue(first)
        self.assertFalse(second)

        self.assertEqual(before, after)
        self.assertEqual(after["status"], "DONE")

        processed = self.fetch_one(
            """
            SELECT COUNT(*) AS count
            FROM service_a.processed
            WHERE job_id = %s
            """,
            (self.job_id,),
        )

        self.assertEqual(processed["count"], 1)

        outbox = self.fetch_one(
            """
            SELECT COUNT(*) AS count
            FROM service_a.outbox
            WHERE payload ->> 'id' = %s
              AND event_type = 'JobPublished'
            """,
            (self.job_id,),
        )

        self.assertEqual(outbox["count"], 1)

    @patch("worker.process_job")
    def test_duplicate_job_accepted(self, mock_process):
        """
        Уровень 1.
        Одна задача доставлена в B дважды.
        """

        mock_process.return_value = "Report created"

        event = self.accepted_event()

        first = handle_task(event)
        second = handle_task(event)

        self.assertTrue(first)
        self.assertFalse(second)

        # Долгая обработка выполнена один раз.
        mock_process.assert_called_once_with(
            "Test report"
        )

        reports = self.fetch_one(
            """
            SELECT COUNT(*) AS count
            FROM service_b.reports
            WHERE job_id = %s
            """,
            (self.job_id,),
        )

        self.assertEqual(reports["count"], 1)

        outbox = self.fetch_one(
            """
            SELECT COUNT(*) AS count
            FROM service_b.outbox
            WHERE payload ->> 'id' = %s
              AND event_type = 'JobCompleted'
            """,
            (self.job_id,),
        )

        self.assertEqual(outbox["count"], 1)

    def test_relay_crash_after_publish(self):
        """
        Уровень 2.

        1. Релей публикует событие.
        2. Происходит сбой до published_at.
        3. Повторный запуск публикует событие ещё раз.
        4. Потребитель применяет эффект один раз.
        """

        rabbit = pika.BlockingConnection(
            rabbitmq_parameters()
        )

        try:
            channel = rabbit.channel()

            channel.confirm_delivery()

            queue = channel.queue_declare(
                queue="",
                exclusive=True,
                auto_delete=True,
            ).method.queue

            completed_at = datetime.now(timezone.utc)

            with get_connection() as connection:
                with connection.cursor() as cursor:

                    cursor.execute(
                        """
                        INSERT INTO service_b.reports (
                            job_id,
                            result,
                            completed_at
                        )
                        VALUES (%s, %s, %s)
                        """,
                        (
                            self.job_id,
                            "Test result",
                            completed_at,
                        ),
                    )

                    event = add_to_outbox(
                        cursor=cursor,
                        schema="service_b",
                        routing_key=queue,
                        event_type="JobCompleted",
                        job_id=self.job_id,
                        data={
                            "result": "Test result",
                            "completedAt": completed_at.isoformat(),
                        },
                    )

            def publisher(routing_key, payload):
                publish_event(
                    channel,
                    routing_key,
                    payload,
                )

            def simulate_crash():
                raise RuntimeError(
                    "Crash after publish"
                )

            # Первая публикация и искусственное падение.
            with self.assertRaises(RuntimeError):
                relay_once(
                    schema="service_b",
                    publisher=publisher,
                    after_publish=simulate_crash,
                    event_id=event["eventId"],
                )

            row = self.fetch_one(
                """
                SELECT published_at
                FROM service_b.outbox
                WHERE id = %s
                """,
                (event["eventId"],),
            )

            self.assertIsNone(row["published_at"])

            # Повторный запуск релея.
            published = relay_once(
                schema="service_b",
                publisher=publisher,
                event_id=event["eventId"],
            )

            self.assertTrue(published)

            row = self.fetch_one(
                """
                SELECT published_at
                FROM service_b.outbox
                WHERE id = %s
                """,
                (event["eventId"],),
            )

            self.assertIsNotNone(row["published_at"])

            received = []

            for _ in range(2):
                method, properties, body = channel.basic_get(
                    queue=queue,
                    auto_ack=False,
                )

                self.assertIsNotNone(method)

                message = json.loads(
                    body.decode("utf-8")
                )

                received.append(message)

                handle_result(message)

                channel.basic_ack(
                    delivery_tag=method.delivery_tag
                )

            # RabbitMQ получил две одинаковые публикации.
            self.assertEqual(received[0], received[1])

            self.assertEqual(
                received[0]["eventId"],
                event["eventId"],
            )

            # Третьего сообщения нет.
            method, _, _ = channel.basic_get(
                queue=queue,
                auto_ack=True,
            )

            self.assertIsNone(method)

            processed = self.fetch_one(
                """
                SELECT COUNT(*) AS count
                FROM service_a.processed
                WHERE job_id = %s
                """,
                (self.job_id,),
            )

            self.assertEqual(processed["count"], 1)

            effects = self.fetch_one(
                """
                SELECT COUNT(*) AS count
                FROM service_a.outbox
                WHERE payload ->> 'id' = %s
                  AND event_type = 'JobPublished'
                """,
                (self.job_id,),
            )

            self.assertEqual(effects["count"], 1)

        finally:
            if rabbit.is_open:
                rabbit.close()

    def test_transaction_rollback(self):
        """
        Проверка атомарности.

        Если транзакция завершилась ошибкой,
        отчёт и запись outbox не сохраняются.
        """

        with self.assertRaises(RuntimeError):

            with get_connection() as connection:
                with connection.cursor() as cursor:

                    cursor.execute(
                        """
                        INSERT INTO service_b.reports (
                            job_id,
                            result,
                            completed_at
                        )
                        VALUES (%s, %s, NOW())
                        """,
                        (
                            self.job_id,
                            "Temporary result",
                        ),
                    )

                    add_to_outbox(
                        cursor=cursor,
                        schema="service_b",
                        routing_key="results",
                        event_type="JobCompleted",
                        job_id=self.job_id,
                    )

                    raise RuntimeError(
                        "Transaction failed"
                    )

        report = self.fetch_one(
            """
            SELECT COUNT(*) AS count
            FROM service_b.reports
            WHERE job_id = %s
            """,
            (self.job_id,),
        )

        outbox = self.fetch_one(
            """
            SELECT COUNT(*) AS count
            FROM service_b.outbox
            WHERE payload ->> 'id' = %s
            """,
            (self.job_id,),
        )

        self.assertEqual(report["count"], 0)
        self.assertEqual(outbox["count"], 0)

    @patch("worker.process_job")
    def test_saga_compensation(self, mock_process):
        """
        Проверка компенсации и её идемпотентности.
        """

        mock_process.return_value = "Invalid report"

        with get_connection() as connection:
            with connection.cursor() as cursor:

                cursor.execute(
                    """
                    UPDATE service_a.jobs
                    SET topic = 'FAIL'
                    WHERE id = %s
                    """,
                    (self.job_id,),
                )

        accepted = self.accepted_event()
        accepted["topic"] = "FAIL"

        handle_task(accepted)

        completed = self.fetch_one(
            """
            SELECT payload
            FROM service_b.outbox
            WHERE payload ->> 'id' = %s
              AND event_type = 'JobCompleted'
            """,
            (self.job_id,),
        )["payload"]

        handle_result(completed)

        job = self.fetch_one(
            """
            SELECT status
            FROM service_a.jobs
            WHERE id = %s
            """,
            (self.job_id,),
        )

        self.assertEqual(
            job["status"],
            "COMPENSATING",
        )

        rejected = self.fetch_one(
            """
            SELECT payload
            FROM service_a.outbox
            WHERE payload ->> 'id' = %s
              AND event_type = 'JobRejected'
            """,
            (self.job_id,),
        )["payload"]

        self.assertTrue(handle_task(rejected))
        self.assertFalse(handle_task(rejected))

        compensated = self.fetch_one(
            """
            SELECT payload
            FROM service_b.outbox
            WHERE payload ->> 'id' = %s
              AND event_type = 'JobCompensated'
            """,
            (self.job_id,),
        )["payload"]

        self.assertTrue(handle_result(compensated))
        self.assertFalse(handle_result(compensated))

        job = self.fetch_one(
            """
            SELECT status, result
            FROM service_a.jobs
            WHERE id = %s
            """,
            (self.job_id,),
        )

        self.assertEqual(job["status"], "CANCELLED")
        self.assertIsNone(job["result"])

        report = self.fetch_one(
            """
            SELECT COUNT(*) AS count
            FROM service_b.reports
            WHERE job_id = %s
            """,
            (self.job_id,),
        )

        self.assertEqual(report["count"], 0)

        # Запоздавший дубль не возвращает результат.
        self.assertFalse(handle_result(completed))

        job = self.fetch_one(
            """
            SELECT status
            FROM service_a.jobs
            WHERE id = %s
            """,
            (self.job_id,),
        )

        self.assertEqual(job["status"], "CANCELLED")


if __name__ == "__main__":
    unittest.main()