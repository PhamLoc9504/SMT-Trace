"""Backfill: reload chosen lake files into Bronze, idempotently.

Usage (pause the DAG first, so the loader has a single writer; then trigger one DAG run):

    uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14
    uv run --env-file .env python -m smt_trace.backfill --source telemetry --dry-run --all

Files are chosen by source (lake prefix) and by their lake partition hour, which is simulated
business time in UTC (`<source>/dt=YYYY-MM-DD/hour=HH/...`): `--from` is inclusive, `--to`
exclusive. Each file is reloaded in one transaction (`bronze.load_file(replace=True)`): its
manifest row and Bronze rows are deleted and written again, so Bronze ends with exactly the same
rows, never duplicates, and a new `_loaded_at`. The next `dbt build` sees those rows above the
facts' watermark and recomputes the touched boards and inspections (`delete+insert`). Running a
backfill twice gives the same Bronze, Silver and Gold rows. Files not yet in the manifest are
simply loaded. Without any filter the command refuses unless `--all` is given.
Exit code: 0 done, 1 a file failed, 2 usage or configuration error.
"""

import argparse
import logging
import re
import sys
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime

from smt_trace.common.config import dwh_dsn, s3_settings
from smt_trace.common.result import ResultObject
from smt_trace.common.s3 import s3_client
from smt_trace.common.uow import UnitOfWork
from smt_trace.loader.bronze import TABLES, ensure_schema, list_lake_keys, load_file, source_of

logger = logging.getLogger(__name__)

_PARTITION = re.compile(r"/dt=(\d{4}-\d{2}-\d{2})/hour=(\d{2})/")


def partition_hour(key: str) -> datetime:
    """The lake partition hour of a key (simulated business time, UTC)."""
    match = _PARTITION.search(key)
    if match is None:
        raise ValueError(f"no dt=/hour= partition in {key}")
    return datetime.fromisoformat(f"{match[1]}T{match[2]}:00:00+00:00")


def select_keys(
    keys: Iterable[str],
    sources: Iterable[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[str]:
    """Data files of the given sources (all six if none) whose partition hour lies in
    [start, end), in sorted order. Keys that are not lake data files are ignored."""
    wanted = set(sources) or set(TABLES)
    chosen = []
    for key in keys:
        try:
            source, hour = source_of(key), partition_hour(key)
        except ValueError:
            continue
        if source in wanted and (start is None or hour >= start) and (end is None or hour < end):
            chosen.append(key)
    return sorted(chosen)


def backfill(
    dsn: str,
    s3,
    bucket: str,
    sources: Iterable[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
    dry_run: bool = False,
    schema: str = "bronze",
) -> ResultObject:
    """Reload the selected lake files into Bronze, one transaction per file, in key order.
    Stops at the first failed file; files reloaded before it stay committed (each is complete)."""
    try:
        keys = select_keys(list_lake_keys(s3, bucket), sources, start, end)
    except Exception as exc:
        logger.exception("backfill could not list the lake")
        return ResultObject(False, message="backfill could not list the lake", error=str(exc))

    data = {"selected": len(keys), "reloaded": 0, "rows": {}, "dry_run": dry_run}
    if dry_run:
        data["files_per_source"] = dict(Counter(source_of(key) for key in keys))
        return ResultObject(True, data=data, message=f"dry run: {len(keys)} file(s) selected")

    try:
        with UnitOfWork(dsn) as uow:
            ensure_schema(uow, schema)
    except Exception as exc:
        logger.exception("backfill could not prepare %s", schema)
        return ResultObject(False, data=data, message="backfill could not start", error=str(exc))

    rows: Counter[str] = Counter()
    for key in keys:
        result = load_file(dsn, s3, bucket, key, schema, replace=True)
        if not result.success:
            data |= {"rows": dict(rows), "failed": key}
            return ResultObject(False, data=data, message=result.message, error=result.error)
        data["reloaded"] += 1
        rows[source_of(key)] += result.data
    data["rows"] = dict(rows)
    return ResultObject(
        True, data=data, message=f"reloaded {data['reloaded']} file(s) into {schema}"
    )


def _hour(text: str) -> datetime:
    """'2026-01-06T06', '2026-01-06T06:00' or '2026-01-06' as a UTC hour."""
    value = datetime.fromisoformat(text)
    value = value if value.tzinfo else value.replace(tzinfo=UTC)
    if (value.minute, value.second, value.microsecond) != (0, 0, 0):
        raise argparse.ArgumentTypeError(f"not a whole hour: {text}")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m smt_trace.backfill", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--source", action="append", choices=TABLES, default=[], help="lake source (repeatable)"
    )
    parser.add_argument(
        "--from", dest="start", type=_hour, help="first partition hour, UTC, e.g. 2026-01-06T06"
    )
    parser.add_argument("--to", dest="end", type=_hour, help="end partition hour, UTC, exclusive")
    parser.add_argument("--all", action="store_true", help="allow reloading the whole lake")
    parser.add_argument("--dry-run", action="store_true", help="only list what would reload")
    args = parser.parse_args(argv)
    if not (args.source or args.start or args.end or args.all):
        parser.error("choose --source, --from/--to, or --all (reload the whole lake)")
    if args.start and args.end and args.start >= args.end:
        parser.error("--from must be before --to")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = s3_settings()
        dsn = dwh_dsn()
    except RuntimeError as exc:
        print(f"backfill is not configured: {exc}")
        return 2
    result = backfill(
        dsn, s3_client(settings), settings.bucket, args.source, args.start, args.end, args.dry_run
    )
    print(result.message)
    print(result.data)
    if result.error:
        print(f"error: {result.error}")
    elif not args.dry_run:
        print("next: trigger one DAG run (or dbt build) to recompute the touched facts")
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
