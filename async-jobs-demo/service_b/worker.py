import logging
import os
import threading
import time

from datetime import datetime, timezone

from common.database import (
    get_connection,
    register_event,
)

from common.messaging import (
    consume_forever,
    TASKS_QUEUE,
    RESULTS_QUEUE,
)

from common.outbox import (
    add_to_outbox,
    relay_forever,
)


logger = logging.getLogger(__name__)

PROCESSING_DELAY = float(
    os.getenv("PROCESSING_DELAY_SECONDS", "2.5")
)

STOP_EVENT = threading.Event()


def process_job(topic: str) -> str:
    """
    Имитация формирования отчёта.
    """

    logger.info(
        "Processing job: %s",
        topic,
    )

    time.sleep(PROCESSING_DELAY)

    return f"Задача «{topic}» выполнена"


def handle_task(event: dict) -> bool:

    event_type = event["event"]
    job_id = event["id"]

    if event_type not in {
        "JobAccepted",
        "JobRejected",
    }:
        raise ValueError(
            f"Unsupported event: {event_type}"
        )

    with get_connection() as connection:
        with connection.cursor() as cursor:

            # Регистрация выполняется до обработки,
            # но фиксируется вместе с результатом.
            if not register_event(
                cursor,
                "service_b",
                event,
            ):
                logger.warning(
                    "Duplicate task ignored: %s",
                    event["eventId"],
                )

                return False

            if event_type == "JobAccepted":

                result = process_job(
                    event["topic"]
                )

                completed_at = datetime.now(
                    timezone.utc
                )

                # Сохранение сформированного отчёта.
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
                        job_id,
                        result,
                        completed_at,
                    ),
                )

                # Событие в той же транзакции.
                add_to_outbox(
                    cursor=cursor,
                    schema="service_b",
                    routing_key=RESULTS_QUEUE,
                    event_type="JobCompleted",
                    job_id=job_id,
                    data={
                        "result": result,
                        "completedAt": completed_at.isoformat(),
                    },
                )

                logger.info(
                    "Report created: jobId=%s",
                    job_id,
                )

                return True

            if event_type == "JobRejected":

                # Компенсация формирования отчёта.
                cursor.execute(
                    """
                    DELETE FROM service_b.reports
                    WHERE job_id = %s
                    """,
                    (job_id,),
                )

                add_to_outbox(
                    cursor=cursor,
                    schema="service_b",
                    routing_key=RESULTS_QUEUE,
                    event_type="JobCompensated",
                    job_id=job_id,
                )

                logger.info(
                    "Report removed: jobId=%s",
                    job_id,
                )

                return True

    return False


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [service-b] %(message)s",
    )

    STOP_EVENT.clear()

    relay_thread = threading.Thread(
        target=relay_forever,
        args=(
            "service_b",
            STOP_EVENT,
        ),
        daemon=True,
        name="outbox-relay-b",
    )

    relay_thread.start()

    logger.info("Service B started")

    try:
        consume_forever(
            TASKS_QUEUE,
            handle_task,
            STOP_EVENT,
        )

    except KeyboardInterrupt:
        logger.info("Service B stopping")

    finally:
        STOP_EVENT.set()
        relay_thread.join(timeout=3)


if __name__ == "__main__":
    main()