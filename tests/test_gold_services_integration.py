"""Gold services against the running DWH. Run with `uv run --env-file .env pytest`.

The S1 assertions read whatever Gold holds (a `smoke` or `full` replay) and skip when the
pipeline has not produced the windows yet. They compare data with data, never with ground truth.
"""

import os
from datetime import timedelta

import pytest

from smt_trace.common.config import dwh_dsn
from smt_trace.services import gold

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("POSTGRES_DWH_PASSWORD"), reason="no database configured"
    ),
]

EXPECTED_KEYS = {
    "fetch_spc_limits": {"line_code", "metric_name", "center", "mr_bar", "ucl", "lcl"},
    "fetch_spec_limits": {"metric_name", "lsl", "usl"},
    "fetch_recipe_versions": {"line_code", "recipe_version", "valid_from_utc", "valid_to_utc"},
    "fetch_batch_versions": {"batch_code", "status", "valid_from_utc"},
    "fetch_batch_usage": {
        "line_code",
        "batch_code",
        "boards",
        "lines_using_batch",
        "current_status",
    },
    "fetch_maintenance": {"maintenance_code", "line_code", "started_at_utc"},
    "fetch_qc_hourly": {
        "line_code",
        "hour_utc",
        "boards",
        "inspections",
        "fails",
        "defect_pct",
        "completeness_pct",
    },
    "fetch_capability": {"line_code", "metric_name", "window_seq", "sample_n", "cp", "cpk"},
    "fetch_data_quality": {"source", "check_name", "observed_n", "total_n", "pct", "load_age_min"},
    "fetch_dbt_test_runs": {"status", "command", "tests_total", "tests_fail", "failed_tests"},
    "fetch_fan_hourly": {"line_code", "hour_utc", "boards", "mean_fan_rpm", "min_fan_rpm"},
    "fetch_qc_by_batch": {
        "line_code",
        "batch_code",
        "defect_pct",
        "paste_defects",
        "mean_void_pct",
        "lines_using_batch",
        "current_status",
    },
}


@pytest.mark.parametrize("name", sorted(EXPECTED_KEYS))
def test_fetch_succeeds_with_expected_columns(name):
    result = getattr(gold, name)(dwh_dsn())

    assert result.success, result.error
    if result.data:
        assert EXPECTED_KEYS[name] <= result.data[0].keys()


@pytest.mark.parametrize("name", ["fetch_spc_points", "fetch_factor_signal_rates"])
def test_metric_fetch_filters_one_metric(name):
    result = getattr(gold, name)(dwh_dsn(), "peak_temp_c")

    assert result.success, result.error
    if result.data:
        assert {"line_code", "recipe_version", "batch_code"} <= result.data[0].keys()


def test_codes_not_uuids_reach_the_dashboard():
    rows = gold.fetch_capability(dwh_dsn()).data + gold.fetch_batch_usage(dwh_dsn()).data
    assert all(not key.endswith("_id") for row in rows for key in row)


def _window_with_recipe_change(rows):
    """Peak-temperature windows where SMT-03 runs a recipe above version 1 at a raised setpoint."""
    peak = [r for r in rows if r["metric_name"] == "peak_temp_c" and r["cpk"] is not None]
    raised = [
        r
        for r in peak
        if r["line_code"] == "SMT-03" and r["recipe_version"] > 1 and r["peak_setpoint_c"] > 245
    ]
    if not raised:
        pytest.skip("Gold has no SMT-03 window with a raised peak setpoint yet")
    return peak, raised[0]


def test_capability_drops_only_on_the_line_whose_recipe_changed():
    peak, changed = _window_with_recipe_change(gold.fetch_capability(dwh_dsn()).data)
    control = next(
        r for r in peak if r["line_code"] == "SMT-02" and r["window_seq"] == changed["window_seq"]
    )

    assert changed["cpk"] < 1.0
    assert control["cpk"] > 1.0
    assert control["recipe_version"] == 1


def test_shared_batch_is_in_control_on_the_unchanged_line():
    rates = gold.fetch_factor_signal_rates(dwh_dsn(), "peak_temp_c").data
    usage = gold.fetch_batch_usage(dwh_dsn()).data
    shared = {u["batch_code"] for u in usage if u["lines_using_batch"] > 1}
    if not shared:
        pytest.skip("no batch shared by both lines in Gold yet")
    on_smt02 = [r for r in rates if r["line_code"] == "SMT-02" and r["batch_code"] in shared]
    raised = [
        r
        for r in rates
        if r["line_code"] == "SMT-03" and r["recipe_version"] > 1 and r["batch_code"] in shared
    ]

    assert on_smt02 and all(r["rule_1_pct"] < 1.0 for r in on_smt02)
    if raised:
        assert max(r["rule_1_pct"] for r in raised) > 50.0


def test_dbt_test_runs_newest_first_and_limited():
    result = gold.fetch_dbt_test_runs(dwh_dsn(), limit=2)

    assert result.success, result.error
    assert len(result.data) <= 2
    finished = [r["finished_at"] for r in result.data]
    assert finished == sorted(finished, reverse=True)


def test_quarantined_shared_batch_stands_out_on_every_line_that_used_it():
    """Data-driven (no ground truth): a batch QA quarantined was used on several lines, and on
    each of them its defect rate and mean void % exceed every other batch of that line."""
    rows = gold.fetch_qc_by_batch(dwh_dsn()).data
    held = {r["batch_code"] for r in rows if r["current_status"] == "QUARANTINED"}
    if not held:
        pytest.skip("Gold has no quarantined batch (smoke has none; full has one)")
    for batch in held:
        mine = [r for r in rows if r["batch_code"] == batch]
        assert len(mine) >= 2
        for r in mine:
            line = r["line_code"]
            others = [o for o in rows if o["line_code"] == line and o["batch_code"] != batch]
            assert r["defect_pct"] > max(o["defect_pct"] for o in others)
            assert r["mean_void_pct"] > max(o["mean_void_pct"] for o in others)


def test_low_fan_hours_run_cold_until_a_corrective_repair_restores_the_fan():
    """Data-driven (no ground truth): hours where a line's fan runs at least 10 % below its own
    median have peak SPC points below center, mostly signalling; a CORRECTIVE maintenance entry
    on that line follows the last low hour, and the fan is back near its median after it."""
    fan = gold.fetch_fan_hourly(dwh_dsn()).data
    by_line: dict[str, list[dict]] = {}
    for row in fan:
        by_line.setdefault(row["line_code"], []).append(row)
    low_lines = {}
    for line, hours in by_line.items():
        median = sorted(h["mean_fan_rpm"] for h in hours)[len(hours) // 2]
        low = [h for h in hours if h["mean_fan_rpm"] < 0.9 * median]
        if low:
            low_lines[line] = (median, low, hours)
    if not low_lines:
        pytest.skip("no line with low fan hours in Gold (smoke has none; full has one)")

    points = gold.fetch_spc_points(dwh_dsn(), "peak_temp_c").data
    maintenance = gold.fetch_maintenance(dwh_dsn()).data
    for line, (median, low, hours) in low_lines.items():
        low_hours = {h["hour_utc"] for h in low}
        cold = [
            p
            for p in points
            if p["line_code"] == line
            and p["reflow_start_utc"].replace(minute=0, second=0, microsecond=0) in low_hours
        ]
        assert cold and sum(p["value"] for p in cold) / len(cold) < cold[0]["center"]
        assert sum(bool(p["is_signal"]) for p in cold) > len(cold) / 2

        last_low = max(low_hours)
        repairs = [
            m
            for m in maintenance
            if m["line_code"] == line
            and m["event_type"] == "CORRECTIVE"
            and last_low <= m["started_at_utc"] <= last_low + timedelta(hours=2)
        ]
        assert repairs, f"no CORRECTIVE maintenance on {line} right after its low fan hours"
        fixed = repairs[0]["ended_at_utc"] or repairs[0]["started_at_utc"]
        after = [h for h in hours if h["hour_utc"] >= fixed]
        assert after and all(abs(h["mean_fan_rpm"] - median) / median < 0.02 for h in after)
