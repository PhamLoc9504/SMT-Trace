from datetime import UTC, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from smt_trace.loader.bronze import TABLES, pending_keys, rows_from_parquet, source_of
from smt_trace.sink.files import Record, to_parquet


def test_tables_are_the_six_lake_sources():
    assert sorted(TABLES) == [
        "erp_material_batch",
        "maintenance_log",
        "mes_production",
        "qc_inspection",
        "recipe",
        "telemetry",
    ]


@pytest.mark.parametrize("source", TABLES)
def test_source_of_reads_the_prefix(source):
    key = f"{source}/dt=2026-01-05/hour=00/topic-0-0-9.parquet"
    assert source_of(key) == source


@pytest.mark.parametrize(
    "key",
    [
        "_check/abc/dt=2026-01-05/hour=00/check.parquet",
        "recipes/dt=2026-01-05/hour=00/x.parquet",
        "recipe/dt=2026-01-05/hour=00/x.json",
    ],
)
def test_source_of_rejects_other_keys(key):
    with pytest.raises(ValueError):
        source_of(key)


def test_pending_keys_are_new_keys_sorted():
    assert pending_keys(["c", "a", "b", "a"], ["b"]) == ["a", "c"]
    assert pending_keys(["a"], ["a"]) == []


def test_rows_from_parquet_column_order():
    at = datetime(2026, 1, 5, tzinfo=UTC)
    records = [
        Record("smt.public.recipe", 0, 5, 1, '{"id":"a"}', '{"op":"c"}', at),
        Record("smt.public.recipe", 0, 6, 2, None, '{"op":"u"}', at),
    ]
    table = pq.read_table(pa.BufferReader(to_parquet(records)))
    key = "recipe/dt=2026-01-05/hour=00/smt.public.recipe-0-5-6.parquet"

    assert list(rows_from_parquet(table, key)) == [
        ('{"op":"c"}', key, "smt.public.recipe", 0, 5),
        ('{"op":"u"}', key, "smt.public.recipe", 0, 6),
    ]
