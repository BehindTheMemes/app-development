import os

import psycopg
from psycopg.rows import dict_row


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://jobs_user:jobs_password@localhost:5432/jobs_db",
)

ALLOWED_SCHEMAS = {"service_a", "service_b"}


def get_connection():
    return psycopg.connect(
        DATABASE_URL,
        row_factory=dict_row,
        connect_timeout=5,
    )


def validate_schema(schema: str) -> None:
    if schema not in ALLOWED_SCHEMAS:
        raise ValueError(f"Unknown schema: {schema}")


def register_event(
    cursor,
    schema: str,
    event: dict,
) -> bool:
    """
    Регистрирует событие в таблице processed.

    True  — событие обрабатывается впервые.
    False — событие уже было обработано.
    """

    validate_schema(schema)

    cursor.execute(
        f"""
        INSERT INTO {schema}.processed (
            event_id,
            job_id,
            event_type
        )
        VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
        RETURNING event_id
        """,
        (
            event["eventId"],
            event["id"],
            event["event"],
        ),
    )

    return cursor.fetchone() is not None