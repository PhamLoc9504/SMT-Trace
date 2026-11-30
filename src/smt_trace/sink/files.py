"""Pure lake-file logic: business time of a message, object keys, grouping, Parquet bytes.

Files hold the raw messages (value = the JSON as received); typing happens in Silver.
"""

import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pyarrow as pa
import pyarrow.parquet as pq

from smt_trace.cdc import TOPIC_PREFIX

TELEMETRY_TOPIC = "smt.telemetry.reflow"

# Plant time is Asia/Singapore: UTC+8 all year, no daylight saving.
PLANT_UTC_OFFSET = timedelta(hours=8)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Source:
    name: str
    time_column: str
    is_local: bool  # naive UTC+8 plant time, otherwise naive UTC


SOURCES = {
    TELEMETRY_TOPIC: Source("telemetry", "sample_ts_utc", False),
    f"{TOPIC_PREFIX}.public.mes_production": Source("mes_production", "reflow_start_local", True),
    f"{TOPIC_PREFIX}.public.qc_inspection": Source("qc_inspection", "received_at_local", True),
    f"{TOPIC_PREFIX}.public.recipe": Source("recipe", "effective_at_utc", False),
    f"{TOPIC_PREFIX}.public.erp_material_batch": Source(
        "erp_material_batch", "status_changed_at_utc", False
    ),
    f"{TOPIC_PREFIX}.public.maintenance_log": Source("maintenance_log", "recorded_at_utc", False),
}

# Subscribing by pattern lets the sink start before Debezium or the simulator creates a topic.
TOPIC_PATTERN = "^(" + "|".join(t.replace(".", r"\.") for t in SOURCES) + ")$"

SCHEMA = pa.schema(
    [
        ("kafka_topic", pa.string()),
        ("kafka_partition", pa.int32()),
        ("kafka_offset", pa.int64()),
        ("kafka_timestamp_ms", pa.int64()),
        ("key", pa.string()),
        ("value", pa.string()),
    ]
)


@dataclass(frozen=True)
class Record:
    topic: str
    partition: int
    offset: int
    timestamp_ms: int
    key: str | None
    value: str
    business_utc: datetime


def business_time(topic: str, value: str | bytes | None) -> datetime:
    """Simulated business time of a message, in UTC. Never an audit column."""
    if value is None:
        raise ValueError(f"{topic}: null message value (tombstones are disabled)")
    source = SOURCES[topic]
    message = json.loads(value)
    if topic == TELEMETRY_TOPIC:
        return datetime.fromisoformat(message[source.time_column]).astimezone(UTC)

    # Debezium envelope. A TIMESTAMP column arrives as epoch micros computed as if it were UTC.
    row = message["before"] if message["op"] == "d" else message["after"]
    at = EPOCH + timedelta(microseconds=row[source.time_column])
    return at - PLANT_UTC_OFFSET if source.is_local else at


def object_key(topic: str, partition: int, hour_utc: datetime, first: int, last: int) -> str:
    source = SOURCES[topic].name
    return (
        f"{source}/dt={hour_utc:%Y-%m-%d}/hour={hour_utc:%H}/"
        f"{topic}-{partition}-{first}-{last}.parquet"
    )


def group_records(records: list[Record]) -> dict[str, list[Record]]:
    """One file per topic, partition and business hour, ordered by offset."""
    groups: dict[tuple, list[Record]] = {}
    for record in records:
        hour = record.business_utc.replace(minute=0, second=0, microsecond=0)
        groups.setdefault((record.topic, record.partition, hour), []).append(record)

    files = {}
    for (topic, partition, hour), group in groups.items():
        group.sort(key=lambda r: r.offset)
        files[object_key(topic, partition, hour, group[0].offset, group[-1].offset)] = group
    return files


def to_parquet(records: list[Record]) -> bytes:
    table = pa.table(
        {
            "kafka_topic": [r.topic for r in records],
            "kafka_partition": [r.partition for r in records],
            "kafka_offset": [r.offset for r in records],
            "kafka_timestamp_ms": [r.timestamp_ms for r in records],
            "key": [r.key for r in records],
            "value": [r.value for r in records],
        },
        schema=SCHEMA,
    )
    buffer = io.BytesIO()
    pq.write_table(table, buffer, compression="zstd")
    return buffer.getvalue()
