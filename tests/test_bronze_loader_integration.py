"""Bronze loader against the running DWH and RustFS, in a throwaway schema.

Needs a replayed lake: register the connector, run the simulator, then
`uv run --env-file .env pytest tests/test_bronze_loader_integration.py`.
Expected counts come from the lake itself, so the real `bronze` schema is never touched.
"""

import io
import os
import uuid
from collections import Counter

import pyarrow.parquet as pq
import pytest
from psycopg import sql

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


@pytest.fixture(scope="module")
def lake():
    """(s3, bucket, keys, expected rows per source), read straight from the lake."""
    settings = s3_settings()
    s3 = s3_client(settings)
    keys = bronze.list_lake_keys(s3, settings.bucket)
    if not keys:
        pytest.skip("lake is empty; replay the smoke preset first")
    expected: Counter[str] = Counter()
    for key in keys:
        body = s3.get_object(Bucket=settings.bucket, Key=key)["Body"].read()
        expected[bronze.source_of(key)] += pq.ParquetFile(io.BytesIO(body)).metadata.num_rows
    return s3, settings.bucket, keys, expected


@pytest.fixture
def schema():
    name = f"bronze_it_{uuid.uuid4().hex[:12]}"
    yield name
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))


def counts(schema: str) -> dict[str, int]:
    with UnitOfWork(dwh_dsn()) as uow:
        result = {
            table: uow.conn.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))
            ).fetchone()[0]
            for table in bronze.TABLES
        }
        result["_manifest_files"], result["_manifest_rows"] = uow.conn.execute(
            sql.SQL("SELECT count(*), coalesce(sum(row_count), 0) FROM {}").format(
                sql.Identifier(schema, bronze.MANIFEST)
            )
        ).fetchone()
    return result


def test_first_run_loads_every_file_with_exact_counts(lake, schema):
    s3, bucket, keys, expected = lake

    result = bronze.load_new_files(dwh_dsn(), s3, bucket, schema)

    assert result.success, result.error
    assert result.data["files_loaded"] == len(keys)
    assert result.data["rows"] == dict(expected)
    got = counts(schema)
    assert {t: got[t] for t in bronze.TABLES} == {t: expected[t] for t in bronze.TABLES}
    assert got["_manifest_files"] == len(keys)
    assert got["_manifest_rows"] == sum(expected.values())


def test_second_run_loads_nothing(lake, schema):
    s3, bucket, keys, _ = lake
    assert bronze.load_new_files(dwh_dsn(), s3, bucket, schema).success
    before = counts(schema)

    result = bronze.load_new_files(dwh_dsn(), s3, bucket, schema)

    assert result.success, result.error
    assert result.data["files_loaded"] == 0
    assert result.data["skipped"] == len(keys)
    assert counts(schema) == before


def test_deleted_manifest_row_reloads_that_file_without_duplicates(lake, schema):
    s3, bucket, keys, _ = lake
    assert bronze.load_new_files(dwh_dsn(), s3, bucket, schema).success
    before = counts(schema)
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(
            sql.SQL("DELETE FROM {} WHERE file_key = %s").format(
                sql.Identifier(schema, bronze.MANIFEST)
            ),
            (keys[0],),
        )

    result = bronze.load_new_files(dwh_dsn(), s3, bucket, schema)

    assert result.success, result.error
    assert result.data["files_loaded"] == 1
    assert counts(schema) == before


def test_failed_file_leaves_no_rows_and_no_manifest_row(lake, schema, monkeypatch):
    s3, bucket, keys, _ = lake
    key = next(k for k in keys if k.startswith("telemetry/"))
    with UnitOfWork(dwh_dsn()) as uow:
        bronze.ensure_schema(uow, schema)

    real_rows = bronze.rows_from_parquet

    def first_row_then_fail(table, file_key):
        rows = real_rows(table, file_key)
        yield next(rows)
        raise RuntimeError("simulated failure mid-COPY")

    monkeypatch.setattr(bronze, "rows_from_parquet", first_row_then_fail)
    result = bronze.load_file(dwh_dsn(), s3, bucket, key, schema)

    assert not result.success
    assert "simulated failure" in result.error
    got = counts(schema)
    assert got["telemetry"] == 0
    assert got["_manifest_files"] == 0
