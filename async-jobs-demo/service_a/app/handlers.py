import logging

from common.database import (
    get_connection,
    register_event,
)

from common.outbox import add_to_outbox

from common.messaging import (
    TASKS_QUEUE,
    AUDIT_QUEUE,
)


logger = logging.getLogger(__name__)


def start_compensation(
    cursor,
    job_id: str,
    reason: str,
):
    cursor.execute(
        """
        UPDATE service_a.jobs
        SET status = 'COMPENSATING',
            result = NULL,
            completed_at = NULL
        WHERE id = %s
        """,
        (job_id,),
    )

    add_to_outbox(
        cursor=cursor,
        schema="service_a",
        routing_key=TASKS_QUEUE,
        event_type="JobRejected",
        job_id=job_id,
        data={
            "reason": reason,
        },
    )

    logger.info(
        "Compensation started: jobId=%s",
        job_id,
    )


def handle_result(event: dict) -> bool:
    event_type = event["event"]
    job_id = event["id"]

    if event_type not in {
        "JobCompleted",
        "JobCompensated",
    }:
        raise ValueError(
            f"Unsupported event: {event_type}"
        )

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute(
                """
                SELECT id, topic, status
                FROM service_a.jobs
                WHERE id = %s
                FOR UPDATE
                """,
                (job_id,),
            )

            job = cursor.fetchone()

            if job is None:
                raise ValueError(
                    f"Unknown job: {job_id}"
                )

            # Проверка идемпотентности.
            if not register_event(
                cursor,
                "service_a",
                event,
            ):
                logger.warning(
                    "Duplicate result ignored: %s",
                    event["eventId"],
                )

                return False

            if event_type == "JobCompleted":

                if job["status"] != "ACCEPTED":
                    logger.warning(
                        "Job is already finalized: %s",
                        job_id,
                    )

                    return False

                # Искусственная ошибка проверки отчёта.
                if job["topic"].strip().upper() == "FAIL":
                    start_compensation(
                        cursor,
                        job_id,
                        "Report validation failed",
                    )

                    return True

                # Публикуем результат для пользователя.
                cursor.execute(
                    """
                    UPDATE service_a.jobs
                    SET status = 'DONE',
                        result = %s,
                        completed_at = %s
                    WHERE id = %s
                    """,
                    (
                        event["result"],
                        event["completedAt"],
                        job_id,
                    ),
                )

                add_to_outbox(
                    cursor=cursor,
                    schema="service_a",
                    routing_key=AUDIT_QUEUE,
                    event_type="JobPublished",
                    job_id=job_id,
                )

                logger.info(
                    "Job completed: %s",
                    job_id,
                )

                return True

            if event_type == "JobCompensated":

                if job["status"] != "COMPENSATING":
                    raise RuntimeError(
                        "Compensation is not expected yet"
                    )

                cursor.execute(
                    """
                    UPDATE service_a.jobs
                    SET status = 'CANCELLED',
                        result = NULL,
                        completed_at = NULL
                    WHERE id = %s
                    """,
                    (job_id,),
                )

                add_to_outbox(
                    cursor=cursor,
                    schema="service_a",
                    routing_key=AUDIT_QUEUE,
                    event_type="JobCancelled",
                    job_id=job_id,
                )

                logger.info(
                    "Job cancelled: %s",
                    job_id,
                )

                return True

    return False