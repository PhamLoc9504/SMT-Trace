"""Bronze loader: lake Parquet files to `bronze.<source>` as raw JSONB, via COPY.

Idempotent through `bronze.load_manifest`: a file listed there is never loaded again, and
each file is loaded in one transaction (delete its rows, COPY, insert the manifest row).
To reprocess files on purpose, use the backfill command (`python -m smt_trace.backfill`), which
reloads them with `load_file(..., replace=True)`.
"""

import logging
from collections import Counter
from collections.abc import Iterable, Iterator

import pyarrow as pa
import pyarrow.parquet as pq
from psycopg import sql

from smt_trace.common.result import ResultObject
from smt_trace.common.uow import UnitOfWork
from smt_trace.sink.files import SOURCES

logger = logging.getLogger(__name__)

# One Bronze table per lake source; the names equal the lake prefixes.
TABLES = tuple(source.name for source in SOURCES.values())
MANIFEST = "load_manifest"

_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS {table} (
    payload          jsonb       NOT NULL,
    _file_key        text        NOT NULL,
    _kafka_topic     text        NOT NULL,
    _kafka_partition int         NOT NULL,
    _kafka_offset    bigint      NOT NULL,
    _loaded_at       timestamptz NOT NULL DEFAULT now()
)
"""

_MANIFEST_DDL = """
CREATE TABLE IF NOT EXISTS {table} (
    file_key  text        PRIMARY KEY,
    source    text        NOT NULL,
    row_count int         NOT NULL,
    loaded_at timestamptz NOT NULL DEFAULT now()
)
"""


def ensure_schema(uow: UnitOfWork, schema: str) -> None:
    """Create the schema, the source tables and the manifest if missing. No foreign keys."""
    uow.conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    for name in TABLES:
        table = sql.Identifier(schema, name)
        uow.conn.execute(sql.SQL(_TABLE_DDL).format(table=table))
        uow.conn.execute(
            sql.SQL("CREATE INDEX IF NOT EXISTS {index} ON {table} (_file_key)").format(
                index=sql.Identifier(f"{name}_file_key_idx"), table=table
            )
        )
    uow.conn.execute(sql.SQL(_MANIFEST_DDL).format(table=sql.Identifier(schema, MANIFEST)))


def source_of(key: str) -> str:
    source = key.split("/", 1)[0]
    if source not in TABLES or not key.endswith(".parquet"):
        raise ValueError(f"not a lake data file: {key}")
    return source


def pending_keys(listed: Iterable[str], loaded: Iterable[str]) -> list[str]:
    """Keys not yet in the manifest, in a deterministic order."""
    return sorted(set(listed) - set(loaded))


def list_lake_keys(s3, bucket: str) -> list[str]:
    """Data files under the 6 source prefixes only (never `_check/` or anything else)."""
    keys = []
    paginator = s3.get_paginator("list_objects_v2")
    for source in TABLES:
        for page in paginator.paginate(Bucket=bucket, Prefix=f"{source}/"):
            keys.extend(item["Key"] for item in page.get("Contents", []))
    return [key for key in keys if key.endswith(".parquet")]


def rows_from_parquet(table: pa.Table, key: str) -> Iterator[tuple]:
    """COPY rows: (payload, _file_key, _kafka_topic, _kafka_partition, _kafka_offset)."""
    columns = [
        table.column(name).to_pylist()
        for name in ("value", "kafka_topic", "kafka_partition", "kafka_offset")
    ]
    for value, topic, partition, offset in zip(*columns, strict=True):
        yield value, key, topic, partition, offset


def _read(s3, bucket: str, key: str) -> pa.Table:
    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    return pq.read_table(pa.BufferReader(body))


def load_file(
    dsn: str, s3, bucket: str, key: str, schema: str = "bronze", replace: bool = False
) -> ResultObject:
    """Load one lake file in one transaction. data = rows loaded (0 if already in the manifest).

    With `replace`, a file already in the manifest is reloaded instead of skipped: its manifest
    row and Bronze rows are deleted and written again in the same transaction, so the result is
    the same rows with a new `_loaded_at` (never duplicates)."""
    try:
        source = source_of(key)
        table = _read(s3, bucket, key)
        manifest = sql.Identifier(schema, MANIFEST)
        target = sql.Identifier(schema, source)
        with UnitOfWork(dsn) as uow:
            if replace:
                uow.conn.execute(
                    sql.SQL("DELETE FROM {} WHERE file_key = %s").format(manifest), (key,)
                )
            already = uow.conn.execute(
                sql.SQL("SELECT 1 FROM {} WHERE file_key = %s").format(manifest), (key,)
            ).fetchone()
            if already:
                return ResultObject(True, data=0, message=f"already loaded {key}")

            uow.conn.execute(sql.SQL("DELETE FROM {} WHERE _file_key = %s").format(target), (key,))
            copy_sql = sql.SQL(
                "COPY {} (payload, _file_key, _kafka_topic, _kafka_partition, _kafka_offset) "
                "FROM STDIN"
            ).format(target)
            with uow.conn.cursor() as cur, cur.copy(copy_sql) as copy:
                for row in rows_from_parquet(table, key):
                    copy.write_row(row)
            uow.conn.execute(
                sql.SQL("INSERT INTO {} (file_key, source, row_count) VALUES (%s, %s, %s)").format(
                    manifest
                ),
                (key, source, table.num_rows),
            )
        return ResultObject(True, data=table.num_rows, message=f"loaded {key}")
    except Exception as exc:
        logger.exception("load failed: %s", key)
        return ResultObject(False, message=f"load failed: {key}", error=str(exc))


def load_new_files(dsn: str, s3, bucket: str, schema: str = "bronze") -> ResultObject:
    """Load every lake file missing from the manifest. Stops at the first failed file;
    files loaded before it stay committed."""
    try:
        with UnitOfWork(dsn) as uow:
            ensure_schema(uow, schema)
            loaded = [
                row[0]
                for row in uow.conn.execute(
                    sql.SQL("SELECT file_key FROM {}").format(sql.Identifier(schema, MANIFEST))
                )
            ]
        listed = list_lake_keys(s3, bucket)
    except Exception as exc:
        logger.exception("bronze load could not start")
        return ResultObject(False, message="bronze load could not start", error=str(exc))

    todo = pending_keys(listed, loaded)
    rows: Counter[str] = Counter()
    files_loaded = 0
    for key in todo:
        result = load_file(dsn, s3, bucket, key, schema)
        if not result.success:
            return ResultObject(
                False,
                data={"files_loaded": files_loaded, "rows": dict(rows), "failed": key},
                message=result.message,
                error=result.error,
            )
        if result.data:
            files_loaded += 1
            rows[source_of(key)] += result.data

    data = {
        "listed": len(listed),
        "skipped": len(listed) - len(todo),
        "files_loaded": files_loaded,
        "rows": dict(rows),
    }
    return ResultObject(True, data=data, message=f"loaded {files_loaded} new file(s) into {schema}")
