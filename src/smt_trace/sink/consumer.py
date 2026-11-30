"""Buffers Kafka messages and flushes them to the lake. Offsets are committed only after
every file of a flush is uploaded, so delivery is at-least-once."""

import logging
import time
from collections.abc import Callable

from confluent_kafka import TopicPartition

from smt_trace.common.result import ResultObject
from smt_trace.sink.files import Record, business_time, group_records, to_parquet

logger = logging.getLogger(__name__)

MAX_ROWS = 20_000
MAX_AGE_S = 30.0


class LakeSink:
    def __init__(
        self,
        consumer,
        s3,
        bucket: str,
        max_rows: int = MAX_ROWS,
        max_age_s: float = MAX_AGE_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.consumer = consumer
        self.s3 = s3
        self.bucket = bucket
        self.max_rows = max_rows
        self.max_age_s = max_age_s
        self.clock = clock
        self.records: list[Record] = []
        self.first_added_at: float | None = None

    def add(self, msg) -> None:
        """Buffer one message. Raises if its business time cannot be read."""
        key = msg.key()
        value = msg.value()
        record = Record(
            topic=msg.topic(),
            partition=msg.partition(),
            offset=msg.offset(),
            timestamp_ms=msg.timestamp()[1],
            key=key.decode() if key is not None else None,
            value=value.decode() if value is not None else None,
            business_utc=business_time(msg.topic(), value),
        )
        if not self.records:
            self.first_added_at = self.clock()
        self.records.append(record)

    def due(self) -> bool:
        if not self.records:
            return False
        return (
            len(self.records) >= self.max_rows
            or self.clock() - self.first_added_at >= self.max_age_s
        )

    def drop(self, partitions: list) -> None:
        """Forget buffered records of revoked partitions; they are re-read after reassignment."""
        revoked = {(p.topic, p.partition) for p in partitions}
        self.records = [r for r in self.records if (r.topic, r.partition) not in revoked]
        if not self.records:
            self.first_added_at = None

    def flush(self) -> ResultObject:
        if not self.records:
            return ResultObject(True, data={"files": 0, "rows": 0}, message="nothing to flush")
        try:
            files = group_records(self.records)
            for key, group in files.items():
                self.s3.put_object(Bucket=self.bucket, Key=key, Body=to_parquet(group))

            next_offsets: dict[tuple[str, int], int] = {}
            for r in self.records:
                tp = (r.topic, r.partition)
                next_offsets[tp] = max(next_offsets.get(tp, 0), r.offset + 1)
            self.consumer.commit(
                offsets=[TopicPartition(t, p, o) for (t, p), o in sorted(next_offsets.items())],
                asynchronous=False,
            )
        except Exception as exc:
            logger.exception("flush failed; offsets not committed")
            return ResultObject(False, message="flush failed", error=repr(exc))

        rows = len(self.records)
        self.records = []
        self.first_added_at = None
        return ResultObject(
            True,
            data={"files": len(files), "rows": rows},
            message=f"flushed {rows} rows to {len(files)} files",
        )
