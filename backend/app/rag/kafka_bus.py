"""Kafka producer/consumer for the "document-uploaded" topic (confluent-kafka)."""

from __future__ import annotations

import json
import logging

from ..config import settings

log = logging.getLogger("teampilot.kafka")
_producer = None


def _conf(**extra) -> dict:
    """Kafka client settings: the broker address plus any extras."""
    return {"bootstrap.servers": settings.kafka_bootstrap, **extra}


def ensure_topic(timeout: float = 10) -> None:
    """Create the topic if it's missing. Raises only if the broker can't be reached.

    If creation itself fails (some brokers restrict admin operations but auto-create
    topics on first use), we log and carry on: subscribing still works once it exists.
    """
    from confluent_kafka.admin import AdminClient, NewTopic
    admin = AdminClient(_conf())
    if settings.kafka_topic in admin.list_topics(timeout=timeout).topics:
        return
    futures = admin.create_topics([NewTopic(settings.kafka_topic, num_partitions=1, replication_factor=1)],
                                  operation_timeout=timeout)
    for topic, fut in futures.items():
        try:
            fut.result(timeout)
            log.info("created topic %s", topic)
        except Exception as e:
            if "TOPIC_ALREADY_EXISTS" not in str(e):
                log.warning("could not create topic %s (%s); relying on auto-create", topic, e)


def producer():
    """The shared Kafka producer, created on first use.

    acks=all: delivery counts as done only once the broker has stored the event.
    """
    global _producer
    if _producer is None:
        from confluent_kafka import Producer
        _producer = Producer(_conf(**{"client.id": "teampilot-api", "acks": "all",
                                      "message.timeout.ms": 10000, "socket.timeout.ms": 5000}))
    return _producer


def publish_document(doc: dict, timeout: float = 3) -> bool:
    """Send a document-uploaded event. Returns False if Kafka didn't confirm delivery.

    The document row is already saved; if this fails the worker's sweeper picks the
    document up later, so an upload never gets lost.
    """
    event = {"document_id": doc["id"], "filename": doc["filename"],
             "storage_path": doc["storage_path"], "uploaded_at": str(doc.get("uploaded_at"))}
    result = {"ok": False}

    def on_delivery(err, msg):
        """Called by the Kafka client with the delivery result."""
        result["ok"] = err is None
        if err:
            log.warning("delivery failed for document %s: %s", doc["id"], err)

    try:
        p = producer()
        p.produce(settings.kafka_topic, key=str(doc["id"]), value=json.dumps(event),
                  on_delivery=on_delivery)
        p.flush(timeout)
    except Exception as e:
        log.warning("could not publish document %s: %s", doc["id"], e)
        return False
    return result["ok"]


def consumer():
    """A Kafka consumer subscribed to the documents topic.

    Offsets are committed by the worker only after a document is processed, so a
    crash means the event is delivered again, not lost.
    """
    from confluent_kafka import Consumer
    c = Consumer(_conf(**{
        "group.id": settings.kafka_group,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,          # commit only after a document is processed
        "max.poll.interval.ms": 30 * 60 * 1000,
        "session.timeout.ms": 30000,
    }))
    c.subscribe([settings.kafka_topic])
    return c
