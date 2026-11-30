"""Lake sink: Kafka (5 CDC topics + telemetry) to Parquet on RustFS.

Usage: python -m smt_trace.sink
A failed flush exits non-zero without committing; the container restarts and re-reads.
"""

import logging
import signal
import sys
import tempfile
from pathlib import Path

from confluent_kafka import Consumer, KafkaError, KafkaException

from smt_trace.common.config import kafka_bootstrap, s3_settings
from smt_trace.common.s3 import ensure_bucket, s3_client
from smt_trace.sink.consumer import LakeSink
from smt_trace.sink.files import TOPIC_PATTERN

logger = logging.getLogger("smt_trace.sink")

GROUP_ID = "smt-lake-sink"
# The Compose health check looks at the age of this file.
HEARTBEAT = Path(tempfile.gettempdir()) / "lake-sink.alive"


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = s3_settings()
    s3 = s3_client(settings)
    if ensure_bucket(s3, settings.bucket):
        logger.info("created bucket %s", settings.bucket)

    consumer = Consumer(
        {
            "bootstrap.servers": kafka_bootstrap(),
            "group.id": GROUP_ID,
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "earliest",
            # Pick up topics created after start-up within seconds, not the 5 min default.
            "topic.metadata.refresh.interval.ms": 10_000,
            "queued.max.messages.kbytes": 16_384,
        }
    )
    sink = LakeSink(consumer, s3, settings.bucket)

    stopping = False

    def stop(_signum, _frame) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    consumer.subscribe([TOPIC_PATTERN], on_revoke=lambda _c, parts: sink.drop(parts))
    logger.info("subscribed to %s", TOPIC_PATTERN)
    try:
        while not stopping:
            HEARTBEAT.touch()
            for msg in consumer.consume(num_messages=1000, timeout=1.0):
                if msg.error():
                    if msg.error().fatal():
                        raise KafkaException(msg.error())
                    if msg.error().code() == KafkaError.UNKNOWN_TOPIC_OR_PART:
                        # Expected until Debezium or the simulator creates the first topic.
                        logger.info("no matching topic yet")
                    else:
                        logger.warning("consumer error: %s", msg.error())
                    continue
                sink.add(msg)
            if sink.due():
                result = sink.flush()
                if not result.success:
                    logger.error("%s: %s", result.message, result.error)
                    return 1
                logger.info(result.message)

        result = sink.flush()
        logger.info("shutdown: %s", result.message)
        return 0 if result.success else 1
    finally:
        consumer.close()


if __name__ == "__main__":
    sys.exit(main())
