"""Check host-to-Kafka connectivity: list, create topic, produce, consume, delete.

Usage: `uv run --env-file .env python scripts/check_kafka.py`
"""

import sys
import time
import uuid

from confluent_kafka import Consumer, KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic

from smt_trace.common.config import kafka_bootstrap
from smt_trace.common.result import ResultObject


def check_kafka() -> ResultObject:
    steps: list[str] = []
    bootstrap = kafka_bootstrap()
    topic = f"smt.check.{uuid.uuid4().hex[:12]}"
    admin = AdminClient({"bootstrap.servers": bootstrap})
    created = False
    try:
        metadata = admin.list_topics(timeout=10)
        steps.append(f"connected to {bootstrap}, {len(metadata.topics)} topic(s)")

        admin.create_topics([NewTopic(topic, num_partitions=1, replication_factor=1)])[
            topic
        ].result(timeout=15)
        created = True
        steps.append(f"created {topic}")

        payload = uuid.uuid4().hex.encode()
        errors: list[str] = []
        producer = Producer({"bootstrap.servers": bootstrap})
        producer.produce(
            topic,
            key=b"check",
            value=payload,
            on_delivery=lambda err, _msg: err and errors.append(str(err)),
        )
        if producer.flush(15) or errors:
            raise RuntimeError(f"produce failed: {errors or 'not delivered'}")
        steps.append("produced 1 message")

        consumer = Consumer(
            {
                "bootstrap.servers": bootstrap,
                "group.id": f"{topic}-reader",
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False,
            }
        )
        try:
            consumer.subscribe([topic])
            deadline = time.monotonic() + 30
            received = None
            while received is None and time.monotonic() < deadline:
                msg = consumer.poll(1.0)
                if msg is None:
                    continue
                if msg.error():
                    raise KafkaException(msg.error())
                received = msg.value()
        finally:
            consumer.close()
        if received != payload:
            raise RuntimeError(f"consumed {received!r}, expected {payload!r}")
        steps.append("consumed the same message")
        return ResultObject(True, data=steps, message="Kafka check passed")
    except Exception as exc:
        return ResultObject(False, data=steps, message="Kafka check failed", error=repr(exc))
    finally:
        if created:
            admin.delete_topics([topic])[topic].result(timeout=15)
            steps.append(f"deleted {topic}")


if __name__ == "__main__":
    result = check_kafka()
    for step in result.data:
        print(f"  ok: {step}")
    print(result.message)
    if result.error:
        print(result.error)
    sys.exit(0 if result.success else 1)
