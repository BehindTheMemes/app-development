import json
import logging
import os
import threading
import time

import pika


logger = logging.getLogger(__name__)

TASKS_QUEUE = "tasks"
RESULTS_QUEUE = "results"
AUDIT_QUEUE = "audit"


def rabbitmq_parameters():
    credentials = pika.PlainCredentials(
        os.getenv("RABBITMQ_USER", "appuser"),
        os.getenv("RABBITMQ_PASSWORD", "apppass"),
    )

    return pika.ConnectionParameters(
        host=os.getenv("RABBITMQ_HOST", "localhost"),
        port=int(os.getenv("RABBITMQ_PORT", "5672")),
        virtual_host=os.getenv("RABBITMQ_VHOST", "/"),
        credentials=credentials,
        heartbeat=30,
        blocked_connection_timeout=10,
        socket_timeout=5,
        connection_attempts=3,
        retry_delay=1,
    )


def declare_queues(channel):
    channel.queue_declare(
        queue=TASKS_QUEUE,
        durable=True,
    )

    channel.queue_declare(
        queue=RESULTS_QUEUE,
        durable=True,
    )

    channel.queue_declare(
        queue=AUDIT_QUEUE,
        durable=True,
    )


def publish_event(
    channel,
    routing_key: str,
    event: dict,
):
    body = json.dumps(
        event,
        ensure_ascii=False,
    ).encode("utf-8")

    channel.basic_publish(
        exchange="",
        routing_key=routing_key,
        body=body,
        properties=pika.BasicProperties(
            content_type="application/json",
            delivery_mode=2,
            message_id=event["eventId"],
            type=event["event"],
            timestamp=int(time.time()),
        ),
        mandatory=True,
    )

    logger.info(
        "Published %s, eventId=%s, jobId=%s",
        event["event"],
        event["eventId"],
        event["id"],
    )


def consume_forever(
    queue_name: str,
    handler,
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

            channel.basic_qos(prefetch_count=1)

            logger.info(
                "Listening to queue %s",
                queue_name,
            )

            def callback(ch, method, properties, body):
                try:
                    event = json.loads(
                        body.decode("utf-8")
                    )

                    handler(event)

                    ch.basic_ack(
                        delivery_tag=method.delivery_tag
                    )

                    logger.info(
                        "Message acknowledged: %s",
                        event["eventId"],
                    )

                except (
                    json.JSONDecodeError,
                    UnicodeDecodeError,
                    KeyError,
                    ValueError,
                    TypeError,
                ):
                    logger.exception(
                        "Invalid message"
                    )

                    ch.basic_nack(
                        delivery_tag=method.delivery_tag,
                        requeue=False,
                    )

                except Exception:
                    logger.exception(
                        "Processing failed. Requeueing message"
                    )

                    stop_event.wait(1)

                    ch.basic_nack(
                        delivery_tag=method.delivery_tag,
                        requeue=True,
                    )

            channel.basic_consume(
                queue=queue_name,
                on_message_callback=callback,
                auto_ack=False,
            )

            while not stop_event.is_set():
                connection.process_data_events(
                    time_limit=1
                )

        except Exception:
            logger.exception(
                "RabbitMQ connection failed"
            )

            stop_event.wait(3)

        finally:
            if connection and connection.is_open:
                try:
                    connection.close()
                except Exception:
                    logger.exception(
                        "Connection closing failed"
                    )