"""Backfill without the stack: key selection, argument checks and the dry run."""

from datetime import UTC, datetime

import pytest

from smt_trace import backfill

KEYS = [
    "telemetry/dt=2026-01-06/hour=05/smt.telemetry.reflow-1-100-199.parquet",
    "telemetry/dt=2026-01-06/hour=06/smt.telemetry.reflow-1-200-299.parquet",
    "telemetry/dt=2026-01-06/hour=13/smt.telemetry.reflow-1-300-399.parquet",
    "telemetry/dt=2026-01-06/hour=14/smt.telemetry.reflow-1-400-499.parquet",
    "mes_production/dt=2026-01-06/hour=06/smt.public.mes_production-0-10-19.parquet",
    "recipe/dt=2026-01-07/hour=00/smt.public.recipe-0-3-3.parquet",
    "_check/probe.parquet",
    "telemetry/README.txt",
]
H6 = datetime(2026, 1, 6, 6, tzinfo=UTC)


class FakeUnitOfWork:
    def __init__(self, dsn):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


H14 = datetime(2026, 1, 6, 14, tzinfo=UTC)


def test_partition_hour_reads_dt_and_hour():
    assert backfill.partition_hour(KEYS[1]) == H6
    with pytest.raises(ValueError):
        backfill.partition_hour("telemetry/x.parquet")


def test_window_includes_start_and_excludes_end():
    assert backfill.select_keys(KEYS, start=H6, end=H14) == sorted([KEYS[1], KEYS[2], KEYS[4]])


def test_source_filter_and_open_window():
    assert backfill.select_keys(KEYS, sources=["mes_production", "recipe"]) == [
        KEYS[4],
        KEYS[5],
    ]
    assert backfill.select_keys(KEYS, sources=["telemetry"], start=H14) == [KEYS[3]]


def test_keys_that_are_not_lake_data_files_are_ignored():
    assert "_check/probe.parquet" not in backfill.select_keys(KEYS)
    assert len(backfill.select_keys(KEYS)) == 6


def test_cli_refuses_without_a_filter_and_with_an_empty_window(capsys):
    for argv in ([], ["--from", "2026-01-06T14", "--to", "2026-01-06T06"]):
        with pytest.raises(SystemExit) as exit_info:
            backfill.parse_args(argv)
        assert exit_info.value.code == 2


def test_cli_parses_hours_and_sources():
    args = backfill.parse_args(
        ["--source", "telemetry", "--source", "recipe", "--from", "2026-01-06T06", "--to",
         "2026-01-06 14:00", "--dry-run"]
    )  # fmt: skip

    assert args.source == ["telemetry", "recipe"]
    assert (args.start, args.end, args.dry_run) == (H6, H14, True)
    with pytest.raises(SystemExit):
        backfill.parse_args(["--from", "2026-01-06T06:30"])


def test_dry_run_reloads_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(backfill, "list_lake_keys", lambda s3, bucket: KEYS)
    monkeypatch.setattr(backfill, "load_file", lambda *a, **k: calls.append(a))

    result = backfill.backfill("dsn", None, "bucket", start=H6, end=H14, dry_run=True)

    assert result.success
    assert calls == []
    assert result.data["selected"] == 3
    assert result.data["files_per_source"] == {"telemetry": 2, "mes_production": 1}


def test_reload_uses_replace_and_stops_at_the_first_failure(monkeypatch):
    from smt_trace.common.result import ResultObject

    seen = []

    def fake_load(dsn, s3, bucket, key, schema, replace):
        seen.append((key, replace))
        ok = not key.startswith("telemetry/dt=2026-01-06/hour=13")
        return ResultObject(ok, data=5, message="x", error=None if ok else "boom")

    monkeypatch.setattr(backfill, "list_lake_keys", lambda s3, bucket: KEYS)
    monkeypatch.setattr(backfill, "load_file", fake_load)
    monkeypatch.setattr(backfill, "UnitOfWork", FakeUnitOfWork)
    monkeypatch.setattr(backfill, "ensure_schema", lambda uow, schema: None)

    result = backfill.backfill("dsn", None, "bucket", start=H6, end=H14)

    assert not result.success
    assert all(replace for _, replace in seen)
    # Sorted order: mes_production h06, telemetry h06, then telemetry h13 fails.
    assert [key for key, _ in seen] == [KEYS[4], KEYS[1], KEYS[2]]
    assert result.data["reloaded"] == 2
    assert result.data["rows"] == {"mes_production": 5, "telemetry": 5}
    assert result.data["failed"] == KEYS[2]
