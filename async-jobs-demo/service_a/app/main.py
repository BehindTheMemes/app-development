import logging
import threading
import uuid

from contextlib import asynccontextmanager

from fastapi import (
    FastAPI,
    HTTPException,
    status,
)

from pydantic import BaseModel, Field

from app.handlers import (
    handle_result,
    start_compensation,
)

from common.database import get_connection

from common.messaging import (
    consume_forever,
    TASKS_QUEUE,
    RESULTS_QUEUE,
)

from common.outbox import (
    add_to_outbox,
    relay_forever,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [service-a] %(message)s",
)

logger = logging.getLogger(__name__)

STOP_EVENT = threading.Event()


class CreateJobRequest(BaseModel):
    topic: str = Field(
        min_length=1,
        max_length=500,
        examples=["Подготовить отчёт"],
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    STOP_EVENT.clear()

    consumer_thread = threading.Thread(
        target=consume_forever,
        args=(
            RESULTS_QUEUE,
            handle_result,
            STOP_EVENT,
        ),
        daemon=True,
        name="results-consumer",
    )

    relay_thread = threading.Thread(
        target=relay_forever,
        args=(
            "service_a",
            STOP_EVENT,
        ),
        daemon=True,
        name="outbox-relay-a",
    )

    consumer_thread.start()
    relay_thread.start()

    logger.info("Service A started")

    try:
        yield

    finally:
        STOP_EVENT.set()

        consumer_thread.join(timeout=3)
        relay_thread.join(timeout=3)

        logger.info("Service A stopped")


app = FastAPI(
    title="Async Jobs API",
    version="2.0.0",
    description="Saga, Transactional Outbox and Idempotency",
    lifespan=lifespan,
)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post(
    "/jobs",
    status_code=status.HTTP_202_ACCEPTED,
)
def create_job(request: CreateJobRequest):

    job_id = str(uuid.uuid4())

    try:
        with get_connection() as connection:
            with connection.cursor() as cursor:

                # Бизнес-данные.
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
                        job_id,
                        request.topic,
                    ),
                )

                # Событие в той же транзакции.
                add_to_outbox(
                    cursor=cursor,
                    schema="service_a",
                    routing_key=TASKS_QUEUE,
                    event_type="JobAccepted",
                    job_id=job_id,
                    data={
                        "topic": request.topic,
                    },
                )

    except Exception as exc:
        logger.exception(
            "Failed to save job"
        )

        raise HTTPException(
            status_code=503,
            detail="Database is temporarily unavailable",
        ) from exc

    logger.info(
        "Job accepted: %s",
        job_id,
    )

    return {
        "id": job_id,
        "status": "ACCEPTED",
    }


@app.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID):

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute(
                """
                SELECT
                    id,
                    topic,
                    status,
                    result,
                    created_at,
                    completed_at
                FROM service_a.jobs
                WHERE id = %s
                """,
                (job_id,),
            )

            job = cursor.fetchone()

    if job is None:
        raise HTTPException(
            status_code=404,
            detail="Job not found",
        )

    return {
        "id": str(job["id"]),
        "topic": job["topic"],
        "status": job["status"],
        "result": job["result"],
        "createdAt": job["created_at"],
        "completedAt": job["completed_at"],
    }


@app.post(
    "/jobs/{job_id}/cancel",
    status_code=status.HTTP_202_ACCEPTED,
)
def cancel_job(job_id: uuid.UUID):

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute(
                """
                SELECT status
                FROM service_a.jobs
                WHERE id = %s
                FOR UPDATE
                """,
                (job_id,),
            )

            job = cursor.fetchone()

            if job is None:
                raise HTTPException(
                    status_code=404,
                    detail="Job not found",
                )

            if job["status"] in {
                "COMPENSATING",
                "CANCELLED",
            }:
                return {
                    "id": str(job_id),
                    "status": job["status"],
                }

            if job["status"] != "DONE":
                raise HTTPException(
                    status_code=409,
                    detail="Only completed jobs can be cancelled",
                )

            start_compensation(
                cursor,
                str(job_id),
                "Cancelled by user",
            )

    return {
        "id": str(job_id),
        "status": "COMPENSATING",
    }