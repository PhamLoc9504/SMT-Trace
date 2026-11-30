import json
from datetime import UTC, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from smt_trace.sink.files import (
    SCHEMA,
    SOURCES,
    TELEMETRY_TOPIC,
    TOPIC_PATTERN,
    Record,
    business_time,
    group_records,
    object_key,
    to_parquet,
)


def micros(at: datetime) -> int:
    """How Debezium encodes a naive TIMESTAMP: epoch micros as if the value were UTC."""
    return int(at.replace(tzinfo=UTC).timestamp() * 1_000_000)


def cdc(row: dict, op: str = "c") -> str:
    before, after = (row, None) if op == "d" else (None, row)
    return json.dumps({"before": before, "after": after, "op": op, "source": {"lsn": 1}})


def record(topic: str, offset: int, at: datetime, partition: int = 0) -> Record:
    return Record(topic, partition, offset, 0, None, "{}", at)


def test_telemetry_uses_sample_time():
    value = json.dumps({"sample_ts_utc": "2026-01-05T12:59:58Z"})
    assert business_time(TELEMETRY_TOPIC, value) == datetime(2026, 1, 5, 12, 59, 58, tzinfo=UTC)


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("recipe", "effective_at_utc"),
        ("erp_material_batch", "status_changed_at_utc"),
        ("maintenance_log", "recorded_at_utc"),
    ],
)
def test_utc_columns_are_taken_as_is(table, column):
    value = cdc({column: micros(datetime(2026, 1, 5, 12, 0))})
    assert business_time(f"smt.public.{table}", value) == datetime(2026, 1, 5, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("table", "column"),
    [("mes_production", "reflow_start_local"), ("qc_inspection", "received_at_local")],
)
def test_local_columns_are_shifted_to_utc(table, column):
    # 06:30 plant time (UTC+8) is 22:30 UTC on the previous day.
    value = cdc({column: micros(datetime(2026, 1, 6, 6, 30))})
    assert business_time(f"smt.public.{table}", value) == datetime(2026, 1, 5, 22, 30, tzinfo=UTC)


def test_delete_event_uses_before_image():
    value = cdc({"effective_at_utc": micros(datetime(2026, 1, 5, 18))}, op="d")
    assert business_time("smt.public.recipe", value) == datetime(2026, 1, 5, 18, tzinfo=UTC)


def test_null_value_is_rejected():
    with pytest.raises(ValueError):
        business_time("smt.public.recipe", None)


def test_object_key_format():
    key = object_key("smt.public.recipe", 0, datetime(2026, 1, 5, 7, tzinfo=UTC), 3, 9)
    assert key == "recipe/dt=2026-01-05/hour=07/smt.public.recipe-0-3-9.parquet"


def test_pattern_matches_exactly_the_six_topics():
    import re

    pattern = re.compile(TOPIC_PATTERN)
    assert all(pattern.match(topic) for topic in SOURCES)
    assert not pattern.match("smt.public.recipe_extra")
    assert not pattern.match("connect-offsets")
    assert len(SOURCES) == 6


def test_flush_spanning_two_hours_writes_two_files():
    h12 = datetime(2026, 1, 5, 12, 59, tzinfo=UTC)
    h13 = datetime(2026, 1, 5, 13, 0, tzinfo=UTC)
    records = [
        record(TELEMETRY_TOPIC, 10, h12, partition=1),
        record(TELEMETRY_TOPIC, 11, h13, partition=1),
        record(TELEMETRY_TOPIC, 12, h12, partition=1),
        record(TELEMETRY_TOPIC, 13, h13, partition=1),
    ]
    files = group_records(records)
    assert sorted(files) == [
        "telemetry/dt=2026-01-05/hour=12/smt.telemetry.reflow-1-10-12.parquet",
        "telemetry/dt=2026-01-05/hour=13/smt.telemetry.reflow-1-11-13.parquet",
    ]
    assert sum(len(group) for group in files.values()) == 4


def test_sources_and_partitions_get_separate_files():
    at = datetime(2026, 1, 5, 0, tzinfo=UTC)
    files = group_records(
        [
            record("smt.public.recipe", 0, at),
            record("smt.public.mes_production", 0, at),
            record(TELEMETRY_TOPIC, 0, at, partition=0),
            record(TELEMETRY_TOPIC, 0, at, partition=1),
        ]
    )
    assert len(files) == 4


def test_parquet_round_trip():
    at = datetime(2026, 1, 5, tzinfo=UTC)
    records = [
        Record("smt.public.recipe", 0, 5, 1700000000000, '{"id":"a"}', '{"op":"c"}', at),
        Record("smt.public.recipe", 0, 6, 1700000000001, None, '{"op":"u"}', at),
    ]
    table = pq.read_table(pa.BufferReader(to_parquet(records)))
    assert table.schema.equals(SCHEMA)
    assert table.column("kafka_offset").to_pylist() == [5, 6]
    assert table.column("key").to_pylist() == ['{"id":"a"}', None]
    assert table.column("value").to_pylist() == ['{"op":"c"}', '{"op":"u"}']
