"""Gold services against the running DWH. Run with `uv run --env-file .env pytest`.

The S1 assertions read whatever Gold holds (a `smoke` or `full` replay) and skip when the
pipeline has not produced the windows yet. They compare data with data, never with ground truth.
"""

import os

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
    "fetch_batch_usage": {"line_code", "batch_code", "boards", "lines_using_batch"},
    "fetch_maintenance": {"maintenance_code", "line_code", "started_at_utc"},
    "fetch_qc_hourly": {"line_code", "hour_utc", "inspections", "fails", "defect_pct"},
    "fetch_capability": {"line_code", "metric_name", "window_seq", "sample_n", "cp", "cpk"},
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
