"""Backfill against the running DWH and RustFS, in a throwaway Bronze schema.

Needs a replayed lake. Loads a few partition hours, then backfills part of them twice: Bronze
keeps exactly the lake's rows (no duplicates), the manifest is unchanged, and only the selected
files get a new load time. The real `bronze` schema is never touched.
"""

import io
import os
import uuid
from datetime import timedelta

import pyarrow.parquet as pq
import pytest
from psycopg import sql

from smt_trace import backfill
from smt_trace.common.config import dwh_dsn, s3_settings
from smt_trace.common.s3 import s3_client
from smt_trace.common.uow import UnitOfWork
from smt_trace.loader import bronze

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.environ.get("POSTGRES_DWH_PASSWORD") and os.environ.get("RUSTFS_ACCESS_KEY")),
        reason="no database or lake configured",
    ),
]


@pytest.fixture
def schema():
    name = f"bronze_it_{uuid.uuid4().hex[:12]}"
    yield name
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))


def snapshot(schema: str) -> dict:
    """Rows per table, duplicate Kafka origins per file, and the manifest load times."""
    with UnitOfWork(dwh_dsn()) as uow:
        tables = {}
        for table in bronze.TABLES:
            ident = sql.Identifier(schema, table)
            total, distinct = uow.conn.execute(
                sql.SQL(
                    "SELECT count(*), count(DISTINCT (_file_key, _kafka_topic, _kafka_partition,"
                    " _kafka_offset)) FROM {}"
                ).format(ident)
            ).fetchone()
            tables[table] = (total, distinct)
        manifest = dict(
            uow.conn.execute(
                sql.SQL("SELECT file_key, loaded_at FROM {}").format(
                    sql.Identifier(schema, bronze.MANIFEST)
                )
            ).fetchall()
        )
    return {"tables": tables, "manifest": manifest}


def test_backfill_twice_keeps_bronze_exact_and_touches_only_the_window(schema):
    settings = s3_settings()
    s3 = s3_client(settings)
    keys = bronze.list_lake_keys(s3, settings.bucket)
    if not keys:
        pytest.skip("lake is empty; replay a preset first")
    first = min(backfill.partition_hour(k) for k in keys)
    loaded = backfill.select_keys(keys, start=first, end=first + timedelta(hours=4))
    window = backfill.select_keys(keys, start=first, end=first + timedelta(hours=2))
    assert window and set(window) < set(loaded)

    with UnitOfWork(dwh_dsn()) as uow:
        bronze.ensure_schema(uow, schema)
    expected = dict.fromkeys(bronze.TABLES, 0)
    for key in loaded:
        body = s3.get_object(Bucket=settings.bucket, Key=key)["Body"].read()
        expected[bronze.source_of(key)] += pq.ParquetFile(io.BytesIO(body)).metadata.num_rows
        assert bronze.load_file(dwh_dsn(), s3, settings.bucket, key, schema).success
    before = snapshot(schema)

    for _ in range(2):
        result = backfill.backfill(
            dwh_dsn(), s3, settings.bucket, start=first, end=first + timedelta(hours=2),
            schema=schema,
        )  # fmt: skip
        assert result.success, result.error
        assert result.data["reloaded"] == len(window)
    after = snapshot(schema)

    assert {t: n for t, (n, _) in after["tables"].items()} == expected
    assert all(total == distinct for total, distinct in after["tables"].values())
    assert set(after["manifest"]) == set(before["manifest"]) == set(loaded)
    changed = {k for k in loaded if after["manifest"][k] != before["manifest"][k]}
    assert changed == set(window)

    dry = backfill.backfill(
        dwh_dsn(), s3, settings.bucket, start=first, dry_run=True, schema=schema
    )
    assert dry.success and dry.data["reloaded"] == 0
    assert snapshot(schema) == after
