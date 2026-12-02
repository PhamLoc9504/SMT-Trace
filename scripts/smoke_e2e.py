"""End-to-end smoke check: the S1, S2 and S3 stories, the injected faults, late QC, the data
quality mart, the dbt test audit, the detected incidents and their grounded report, and the Power
BI tables (gold.bi_*), from Gold. The Streamlit app is checked with AppTest on the host; its
optional container (Compose profile dev-ui) is checked over HTTP only when it is running.

Usage:
    uv run --env-file .env python scripts/smoke_e2e.py              # check the running stack
    uv run --env-file .env python scripts/smoke_e2e.py --reset      # DELETES all local data, then
                                                                    # replays and checks
    ... --preset full                                               # expectations for `full`

Expectations come from the preset (board counts) and from scenarios/ground_truth.yaml (scenario
windows, affected and control lines, distractor timing, injected fault counts). S2 and S3 exist
only on `full`; on `smoke` their checks report SKIP, which is not a failure. A verification
script may read ground truth; it never writes it anywhere. --reset replays with the late QC
records held back, checks that state after a DAG run, releases them and runs the DAG again, so
the final checks see late records that went through the incremental facts.
Exit code: 0 all checks pass, 1 a check failed, 2 setup or a reset step failed.
"""

import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from psycopg import sql

from smt_trace.common.config import dwh_dsn, oltp_dsn, s3_settings
from smt_trace.common.s3 import s3_client
from smt_trace.common.schema_check import find_foreign_keys
from smt_trace.common.uow import UnitOfWork
from smt_trace.loader.bronze import list_lake_keys, pending_keys
from smt_trace.services import gold
from smt_trace.simulator.preset import load_preset
from smt_trace.simulator.profile import SAMPLES_PER_BOARD

REPO = Path(__file__).resolve().parents[1]
DASHBOARD_URL = "http://127.0.0.1:8501"
METRICS = ("peak_temp_c", "tal_s", "soak_time_s", "ramp_rate_c_per_s")
# Files whose deployed copy must match the repository (paths inside the dashboard image), checked
# only when the optional dashboard container (profile dev-ui) is running.
DEPLOYED_FILES = {
    "dashboard/app.py": "/app/dashboard/app.py",
    "dashboard/charts.py": "/app/dashboard/charts.py",
    "src/smt_trace/services/gold.py": "/app/src/smt_trace/services/gold.py",
    "src/smt_trace/common/config.py": "/app/src/smt_trace/common/config.py",
    "src/smt_trace/report/template.py": "/app/src/smt_trace/report/template.py",
    "src/smt_trace/report/validator.py": "/app/src/smt_trace/report/validator.py",
    "src/smt_trace/report/llm.py": "/app/src/smt_trace/report/llm.py",
}
DAG_RUN_TIMEOUT_S = 20 * 60
DBT = "/home/airflow/dbt-venv/bin/dbt"
# Incremental models compared with a full rebuild; compiled into a target path of their own, so
# the check never touches the DAG's /tmp/dbt/target.
INCREMENTAL_FACTS = ("fct_board_reflow", "fct_qc_inspection")
COMPARE_TARGET = "/tmp/dbt/e2e-compare"
LATE_QC_MIN_DELAY_MIN, LATE_QC_MAX_DELAY_MIN = 120, 720
# S2 / S3 thresholds, the same as tests/test_scenario_s2.py and tests/test_scenario_s3.py.
S2_MIN_FAIL_PCT = 4.0  # defect % of the shared batch on every affected line
S2_MIN_VOID_RISE = 4.0  # its mean void % above every other batch of the line
MAX_THERMAL_SHIFT_C = 1.0  # a window mean this close to the frozen center has not moved
MAX_RULE_1_SHARE = 0.01  # an unmoved line: rule 1 on at most 1 % of its points
S3_MIN_FAN_DROP = 0.15  # fan speed lost in the last 2 window hours
FAN_TOL = 0.01  # "normal" fan speed: within 1 % of the line's baseline
S3_MIN_LATE_FAIL_PCT = 4.0  # QC fail % in the last quarter of the window
MAX_NORMAL_FAIL_PCT = 3.0  # QC fail % in the first quarter and after the repair
SUSTAINED_SHARE = 0.3  # an hour with at least this share of flagged points carries the signal
MIN_TREND_LEAD_H = 3  # trend rules (2, 3) lead rule 1 by at least this many hours
# A detected incident matches a scenario when its start lies this close to the window start (S3
# is a gradual drift: the first sustained signal comes hours after the wear begins) and its end
# lies within INCIDENT_END_TOL of the window end, or inside the window.
INCIDENT_START_TOL = {
    "S1": timedelta(minutes=30),
    "S2": timedelta(hours=2),
    "S3": timedelta(hours=8),
}
INCIDENT_END_TOL = timedelta(hours=1)


class CheckFailed(Exception):
    pass


class CheckSkipped(Exception):
    """The check does not apply to this preset (reported as SKIP, not a failure)."""


class SetupError(Exception):
    pass


@dataclass(frozen=True)
class Scenario:
    """One ground-truth scenario on this preset, as UTC times."""

    id: str
    affected: tuple[str, ...]
    control: tuple[str, ...]
    start: datetime
    end: datetime
    cause_category: str
    distractor_category: str


@dataclass(frozen=True)
class Expect:
    """What a complete replay of the preset must show, from the preset and ground truth."""

    preset: str
    affected: str
    control: str
    lines: tuple[str, ...]
    window_start: datetime
    window_end: datetime
    boards_total: int
    boards_baseline: int
    boards_window: int
    faults: dict  # ground_truth injected_faults[preset]
    start_utc: datetime
    baseline_start: datetime
    baseline_end: datetime
    s2: Scenario | None  # None when the preset does not configure the scenario
    s3: Scenario | None
    scenarios: tuple[Scenario, ...]  # every scenario configured on the preset


def scenario(truth: dict, scenario_id: str, preset_name: str, start: datetime) -> Scenario | None:
    s = next(s for s in truth["scenarios"] if s["id"] == scenario_id)
    window = s["windows"].get(preset_name)
    if window is None:
        return None
    return Scenario(
        id=scenario_id,
        affected=tuple(s["affected_lines"]),
        control=tuple(s["control_lines"]),
        start=start + timedelta(hours=window["start_h"]),
        end=start + timedelta(hours=window["end_h"]),
        cause_category=s["true_cause_category"],
        distractor_category=s["distractor_category"],
    )


def expectations(preset_name: str) -> Expect:
    preset = load_preset(preset_name)
    truth = yaml.safe_load((REPO / "scenarios" / "ground_truth.yaml").read_text(encoding="utf-8"))
    s1 = next(s for s in truth["scenarios"] if s["id"] == "S1")
    window = s1["windows"][preset_name]
    per_hour = 60 / preset.board_interval_min
    lines = tuple(line.line_code for line in preset.lines)
    return Expect(
        preset=preset_name,
        affected=s1["affected_lines"][0],
        control=s1["control_lines"][0],
        lines=lines,
        window_start=preset.start_utc + timedelta(hours=window["start_h"]),
        window_end=preset.start_utc + timedelta(hours=window["end_h"]),
        boards_total=round(preset.duration_h * per_hour) * len(lines),
        boards_baseline=round(
            (truth["baseline"]["end_h"] - truth["baseline"]["start_h"]) * per_hour
        ),
        boards_window=round((window["end_h"] - window["start_h"]) * per_hour),
        faults=truth["injected_faults"][preset_name],
        start_utc=preset.start_utc,
        baseline_start=preset.start_utc + timedelta(hours=truth["baseline"]["start_h"]),
        baseline_end=preset.start_utc + timedelta(hours=truth["baseline"]["end_h"]),
        s2=scenario(truth, "S2", preset_name, preset.start_utc),
        s3=scenario(truth, "S3", preset_name, preset.start_utc),
        scenarios=tuple(
            found
            for sid in ("S1", "S2", "S3")
            if (found := scenario(truth, sid, preset_name, preset.start_utc)) is not None
        ),
    )


def data(result) -> list[dict]:
    if not result.success:
        raise CheckFailed(f"{result.message}: {result.error}")
    return result.data


def in_window(rows: list[dict], e: Expect, line: str) -> list[dict]:
    return [
        r
        for r in rows
        if r["line_code"] == line and e.window_start <= r["reflow_start_utc"] < e.window_end
    ]


# --- checks: each returns a detail string or raises CheckFailed --------------------------------


def check_pipeline_complete(e: Expect) -> str:
    settings = s3_settings()
    listed = list_lake_keys(s3_client(settings), settings.bucket)
    with UnitOfWork(dwh_dsn()) as uow:
        loaded = [r[0] for r in uow.conn.execute("select file_key from bronze.load_manifest")]
    pending = pending_keys(listed, loaded)
    if not listed:
        raise CheckFailed("the lake is empty: replay first (or use --reset)")
    if pending:
        raise CheckFailed(f"{len(pending)} lake file(s) not in Bronze yet, e.g. {pending[0]}")
    boards = sum(r["boards"] for r in data(gold.fetch_batch_usage(dwh_dsn())))
    if boards != e.boards_total:
        raise CheckFailed(f"fct_board_reflow has {boards} boards, expected {e.boards_total}")
    return f"{len(listed)} lake files all in Bronze; {boards} boards in Gold"


def check_spc_limits(e: Expect) -> str:
    rows = data(gold.fetch_spc_limits(dwh_dsn()))
    keys = {(r["line_code"], r["metric_name"]) for r in rows}
    missing = {(line, m) for line in e.lines for m in METRICS} - keys
    if missing:
        raise CheckFailed(f"no frozen limits for {sorted(missing)}")
    wrong = [
        f"{r['line_code']}/{r['metric_name']}={r['baseline_n']}"
        for r in rows
        if r["baseline_n"] != e.boards_baseline
    ]
    if wrong:
        raise CheckFailed(f"baseline_n should be {e.boards_baseline}: {', '.join(wrong)}")
    return f"{len(rows)} rows (lines x 4 metrics), baseline_n = {e.boards_baseline} everywhere"


def check_affected_window(e: Expect) -> str:
    points = in_window(data(gold.fetch_spc_points(dwh_dsn(), "peak_temp_c")), e, e.affected)
    versions = sorted({p["recipe_version"] for p in points})
    hits = sum(1 for p in points if p["rule_1"])
    if len(points) != e.boards_window:
        raise CheckFailed(f"{len(points)} points in the window, expected {e.boards_window}")
    if versions != [2]:
        raise CheckFailed(f"recipe versions in the window are {versions}, expected [2]")
    if hits != len(points):
        raise CheckFailed(f"rule 1 on {hits}/{len(points)} points, expected all")
    mean = sum(p["value"] for p in points) / len(points)
    return (
        f"{e.affected} peak: v2 on all {len(points)} points, rule 1 {hits}/{len(points)}, "
        f"mean {mean:.2f} C"
    )


def check_control_window(e: Expect) -> str:
    points = in_window(data(gold.fetch_spc_points(dwh_dsn(), "peak_temp_c")), e, e.control)
    hits = sum(1 for p in points if p["rule_1"])
    if len(points) != e.boards_window:
        raise CheckFailed(f"{len(points)} points in the window, expected {e.boards_window}")
    if hits:
        raise CheckFailed(f"rule 1 on {hits} control points, expected 0")
    return f"{e.control} peak: rule 1 on 0/{len(points)} points in the same window"


def check_capability(e: Expect) -> str:
    rows = [r for r in data(gold.fetch_capability(dwh_dsn())) if r["metric_name"] == "peak_temp_c"]
    affected = next(
        (
            r
            for r in rows
            if r["line_code"] == e.affected
            and r["window_start_utc"] == e.window_start
            and r["window_end_utc"] == e.window_end
        ),
        None,
    )
    if affected is None:
        windows = sorted({(str(r["window_start_utc"]), str(r["window_end_utc"])) for r in rows})
        raise CheckFailed(f"no capability window equals the S1 window; windows: {windows}")
    control = next(
        (
            r
            for r in rows
            if r["line_code"] == e.control and r["window_seq"] == affected["window_seq"]
        ),
        None,
    )
    if control is None:
        raise CheckFailed(f"{e.control} has no row for window {affected['window_seq']}")
    if affected["cpk"] is None or affected["cpk"] >= 0:
        raise CheckFailed(f"{e.affected} Cpk {affected['cpk']}, expected < 0")
    if control["cpk"] is None or control["cpk"] <= 1.0:
        raise CheckFailed(f"{e.control} Cpk {control['cpk']}, expected > 1.0")
    return (
        f"W{affected['window_seq']} matches the S1 window: {e.affected} Cpk "
        f"{affected['cpk']:.3f} (v{affected['recipe_version']}), {e.control} Cpk "
        f"{control['cpk']:.3f}"
    )


def check_shared_batch(e: Expect) -> str:
    usage = data(gold.fetch_batch_usage(dwh_dsn()))
    early = e.window_start - timedelta(minutes=30)
    by_batch: dict[str, dict[str, datetime]] = {}
    for u in usage:
        by_batch.setdefault(u["batch_code"], {})[u["line_code"]] = u["first_reflow_utc"]
    shared = [
        code
        for code, firsts in by_batch.items()
        if set(firsts) == set(e.lines) and all(early <= t < e.window_start for t in firsts.values())
    ]
    if len(shared) != 1:
        raise CheckFailed(
            f"expected one batch starting on every line just before the window, found {shared}"
        )
    batch = shared[0]
    rates = data(gold.fetch_factor_signal_rates(dwh_dsn(), "peak_temp_c"))
    control = [r for r in rates if r["line_code"] == e.control and r["batch_code"] == batch]
    worst = max((r["rule_1_pct"] for r in control), default=None)
    if worst is None or worst > 0:
        raise CheckFailed(f"{batch} on {e.control}: rule 1 {worst} %, expected 0")
    return f"{batch} used by {', '.join(e.lines)}; rule 1 on {e.control} 0 % -> ruled out"


def sim_h(e: Expect, at: datetime) -> float:
    """Simulated hours after the preset start (the ground-truth time unit)."""
    return (at - e.start_utc).total_seconds() / 3600


def between(rows: list[dict], key: str, start: datetime, end: datetime) -> list[dict]:
    return [r for r in rows if start <= r[key] < end]


def peak_points(line: str) -> tuple[list[dict], float]:
    """The line's peak-temperature SPC points and its frozen center."""
    points = [
        p for p in data(gold.fetch_spc_points(dwh_dsn(), "peak_temp_c")) if p["line_code"] == line
    ]
    limits = data(gold.fetch_spc_limits(dwh_dsn()))
    center = next(
        (
            r["center"]
            for r in limits
            if r["line_code"] == line and r["metric_name"] == "peak_temp_c"
        ),
        None,
    )
    if center is None:
        raise CheckFailed(f"no frozen peak_temp_c limits for {line}")
    return points, float(center)


def check_s2_quarantined_batch(e: Expect) -> str:
    """One paste batch on every affected line through the window, quarantined at its end; its
    QC (defects, voids, paste defects) stands out on each line while thermal metrics stay put,
    and maintenance on only one line cannot explain a change on all of them."""
    s = e.s2
    if s is None:
        raise CheckSkipped(f"S2 is not configured on {e.preset}")
    usage = data(gold.fetch_batch_usage(dwh_dsn()))
    slack = timedelta(minutes=5)
    starting = {
        u["batch_code"]
        for u in usage
        if u["line_code"] in s.affected and s.start <= u["first_reflow_utc"] < s.start + slack
    }
    candidates = [
        code
        for code in starting
        if {u["line_code"] for u in usage if u["batch_code"] == code} == set(s.affected)
    ]
    if len(candidates) != 1:
        raise CheckFailed(
            f"expected one batch starting on {s.affected} at the window, got {candidates}"
        )
    batch = candidates[0]
    for u in (u for u in usage if u["batch_code"] == batch):
        if u["last_reflow_utc"] >= s.end or u["last_reflow_utc"] < s.end - slack:
            raise CheckFailed(f"{batch} on {u['line_code']} last used {u['last_reflow_utc']}")

    statuses = [r for r in data(gold.fetch_batch_versions(dwh_dsn())) if r["batch_code"] == batch]
    if [r["status"] for r in statuses] != ["RELEASED", "IN_USE", "QUARANTINED"]:
        raise CheckFailed(f"{batch} status history {[r['status'] for r in statuses]}")
    held = statuses[-1]
    if held["valid_from_utc"] != s.end or not held["is_current"]:
        raise CheckFailed(f"{batch} QUARANTINED from {held['valid_from_utc']}, expected {s.end}")

    qc = data(gold.fetch_qc_by_batch(dwh_dsn()))
    found = []
    for line in s.affected:
        mine = next(r for r in qc if r["line_code"] == line and r["batch_code"] == batch)
        others = [r for r in qc if r["line_code"] == line and r["batch_code"] != batch]
        if mine["defect_pct"] < S2_MIN_FAIL_PCT or mine["defect_pct"] <= max(
            o["defect_pct"] for o in others
        ):
            raise CheckFailed(
                f"{batch} on {line}: defect {mine['defect_pct']:.2f} % does not stand out"
            )
        if mine["mean_void_pct"] < max(o["mean_void_pct"] for o in others) + S2_MIN_VOID_RISE:
            raise CheckFailed(f"{batch} on {line}: mean void {mine['mean_void_pct']:.2f} % too low")
        if mine["paste_defects"] * 2 <= mine["fails"]:
            raise CheckFailed(f"{batch} on {line}: {mine['paste_defects']}/{mine['fails']} paste")

        points, center = peak_points(line)
        hit = between(points, "reflow_start_utc", s.start, s.end)
        mean = sum(p["value"] for p in hit) / len(hit)
        rule_1 = sum(bool(p["rule_1"]) for p in hit)
        if abs(mean - center) > MAX_THERMAL_SHIFT_C or rule_1 > MAX_RULE_1_SHARE * len(hit):
            raise CheckFailed(
                f"{line} peak moved in the S2 window: mean {mean:.2f} vs {center:.2f}, "
                f"rule 1 {rule_1}/{len(hit)}"
            )
        found.append((line, mine))

    maintenance = between(data(gold.fetch_maintenance(dwh_dsn())), "started_at_utc", s.start, s.end)
    maintained = sorted({m["line_code"] for m in maintenance})
    if len(maintained) >= len(s.affected):
        raise CheckFailed(f"maintenance on {maintained} in the window: cannot be ruled out")
    defects = "/".join(f"{r['defect_pct']:.2f}" for _, r in found)
    voids = "/".join(f"{r['mean_void_pct']:.1f}" for _, r in found)
    return (
        f"{batch} on {', '.join(s.affected)}: defect {defects} %, void {voids}, peak unmoved, "
        f"QUARANTINED at h{sim_h(e, s.end):g}; maintenance only on {', '.join(maintained)} "
        "-> ruled out"
    )


def sustained_onset(points: list[dict], flag: Callable[[dict], bool]) -> datetime | None:
    """First hour in which at least SUSTAINED_SHARE of the points carry the flag."""
    per_hour: dict[datetime, list[bool]] = {}
    for p in points:
        hour = p["reflow_start_utc"].replace(minute=0, second=0, microsecond=0)
        per_hour.setdefault(hour, []).append(flag(p))
    return next(
        (h for h, flags in sorted(per_hour.items()) if sum(flags) >= SUSTAINED_SHARE * len(flags)),
        None,
    )


def fail_pct(hours: list[dict]) -> float:
    inspected = sum(h["inspections"] for h in hours)
    return 100 * sum(h["fails"] for h in hours) / inspected if inspected else 0.0


def check_s3_fan_drift(e: Expect) -> str:
    """The affected line's fan loses speed gradually through the window and is restored by a
    CORRECTIVE repair at its end; the peak drifts (trend rules before rule 1), QC fails rise late,
    the control line does not move, and the batch rollover inside the window is ruled out."""
    s = e.s3
    if s is None:
        raise CheckSkipped(f"S3 is not configured on {e.preset}")
    line = s.affected[0]
    fan = data(gold.fetch_fan_hourly(dwh_dsn()))

    def fan_mean(code: str, start: datetime, end: datetime) -> float:
        rows = between([f for f in fan if f["line_code"] == code], "hour_utc", start, end)
        if not rows:
            raise CheckFailed(f"no fan speed for {code} in {start:%m-%d %H}-{end:%H}")
        return sum(r["mean_fan_rpm"] for r in rows) / len(rows)

    hour = timedelta(hours=1)
    base = fan_mean(line, e.baseline_start, e.baseline_end)
    first = fan_mean(line, s.start, s.start + hour)
    last = fan_mean(line, s.end - 2 * hour, s.end)
    after = fan_mean(line, s.end, s.end + 4 * hour)
    blocks = [
        fan_mean(line, s.start + i * 4 * hour, s.start + (i + 1) * 4 * hour)
        for i in range(int((s.end - s.start) / (4 * hour)))
    ]
    if abs(first - base) > FAN_TOL * base or abs(after - base) > FAN_TOL * base:
        raise CheckFailed(
            f"{line} fan not normal at the window edges: {base:.0f}/{first:.0f}/{after:.0f}"
        )
    if last > (1 - S3_MIN_FAN_DROP) * base:
        raise CheckFailed(f"{line} fan {last:.0f} rpm at the window end, base {base:.0f}")
    if any(later >= earlier for earlier, later in zip(blocks, blocks[1:], strict=False)):
        raise CheckFailed(f"{line} fan does not fall steadily: {[round(b) for b in blocks]}")
    for control in s.control:
        control_base = fan_mean(control, e.baseline_start, e.baseline_end)
        rows = between([f for f in fan if f["line_code"] == control], "hour_utc", s.start, s.end)
        if any(abs(r["mean_fan_rpm"] - control_base) > FAN_TOL * control_base for r in rows):
            raise CheckFailed(f"control {control} fan moved in the window")

    points, center = peak_points(line)
    hit = between(points, "reflow_start_utc", s.start, s.end)
    trend_onset = sustained_onset(hit, lambda p: bool(p["rule_2"] or p["rule_3"]))
    rule_1_onset = sustained_onset(hit, lambda p: bool(p["rule_1"]))
    if trend_onset is None or rule_1_onset is None:
        raise CheckFailed(f"{line} peak: trend onset {trend_onset}, rule 1 onset {rule_1_onset}")
    if rule_1_onset - trend_onset < MIN_TREND_LEAD_H * hour:
        raise CheckFailed(
            f"{line} peak: trend rules from h{sim_h(e, trend_onset):g}, rule 1 from "
            f"h{sim_h(e, rule_1_onset):g}: not a gradual drift"
        )
    drifted = [p["value"] for p in hit if p["reflow_start_utc"] >= trend_onset]
    if sum(drifted) / len(drifted) >= center:
        raise CheckFailed(f"{line} peak after the trend onset is not below center {center:.2f}")
    for control in s.control:
        control_points, _ = peak_points(control)
        control_hit = between(control_points, "reflow_start_utc", s.start, s.end)
        rule_1 = sum(bool(p["rule_1"]) for p in control_hit)
        if rule_1 > MAX_RULE_1_SHARE * len(control_hit):
            raise CheckFailed(f"control {control}: rule 1 on {rule_1}/{len(control_hit)} points")

    qc = [q for q in data(gold.fetch_qc_hourly(dwh_dsn())) if q["line_code"] == line]
    quarter = (s.end - s.start) / 4
    early = fail_pct(between(qc, "hour_utc", s.start, s.start + quarter))
    late = fail_pct(between(qc, "hour_utc", s.end - quarter, s.end))
    repaired = fail_pct(between(qc, "hour_utc", s.end, s.end + 4 * hour))
    if (
        early >= MAX_NORMAL_FAIL_PCT
        or late < S3_MIN_LATE_FAIL_PCT
        or repaired >= MAX_NORMAL_FAIL_PCT
    ):
        raise CheckFailed(
            f"{line} QC fail early {early:.2f} %, late {late:.2f} %, after repair {repaired:.2f} %"
        )

    maintenance = data(gold.fetch_maintenance(dwh_dsn()))
    repairs = [
        m
        for m in maintenance
        if m["line_code"] == line
        and m["event_type"] == "CORRECTIVE"
        and m["started_at_utc"] == s.end
    ]
    alarms = [
        m
        for m in maintenance
        if m["line_code"] == line
        and m["event_type"] == "INSPECTION"
        and s.start < m["started_at_utc"] < s.end
    ]
    unplanned_control = [
        m
        for m in between(maintenance, "started_at_utc", s.start, s.end + hour)
        if m["line_code"] in s.control and m["event_type"] != "PREVENTIVE"
    ]
    if len(repairs) != 1 or not alarms or unplanned_control:
        raise CheckFailed(
            f"maintenance: {len(repairs)} CORRECTIVE at the window end, {len(alarms)} INSPECTION "
            f"in it, {len(unplanned_control)} unplanned on the control line"
        )

    usage = [u for u in data(gold.fetch_batch_usage(dwh_dsn())) if u["line_code"] == line]
    rollovers = [u for u in usage if s.start < u["first_reflow_utc"] < s.end]
    near_repair = [u for u in usage if abs(u["first_reflow_utc"] - s.end) <= timedelta(minutes=30)]
    if len(rollovers) != 1 or near_repair:
        raise CheckFailed(
            f"{line}: {len(rollovers)} batch starts in the window, {len(near_repair)} at the repair"
        )
    rollover = rollovers[0]
    before = between(
        hit, "reflow_start_utc", rollover["first_reflow_utc"] - hour, rollover["first_reflow_utc"]
    )
    before_mean = sum(p["value"] for p in before) / len(before)
    if center - before_mean < MAX_THERMAL_SHIFT_C:
        raise CheckFailed(
            f"{line} peak {before_mean:.2f} just before the rollover: drift not yet begun"
        )
    return (
        f"{line} fan {base:.0f} -> {last:.0f} rpm (-{100 * (1 - last / base):.0f} %), back to "
        f"{after:.0f} after CORRECTIVE at h{sim_h(e, s.end):g}; trend rules from "
        f"h{sim_h(e, trend_onset):g}, rule 1 from h{sim_h(e, rule_1_onset):g}; QC {early:.1f} % -> "
        f"{late:.1f} %; {rollover['batch_code']} rollover at "
        f"h{sim_h(e, rollover['first_reflow_utc']):g} after the drift began -> ruled out"
    )


def match_incidents(e: Expect) -> list[tuple[Scenario, dict]]:
    """Pair every scenario's affected line with exactly one detected incident (gold.mart_incident),
    or fail: start within INCIDENT_START_TOL of the window start, end within INCIDENT_END_TOL of
    the window end or inside the window; no incident on a control line in the window; and no
    incident outside every scenario (the baseline included)."""
    incidents = data(gold.fetch_incidents(dwh_dsn()))
    problems, pairs = [], []
    for s in e.scenarios:
        for line in s.affected + s.control:
            hits = [
                i
                for i in incidents
                if i["line_code"] == line
                and i["window_start_utc"] < s.end
                and i["window_end_utc"] > s.start
            ]
            if line in s.control:
                if hits:
                    problems.append(f"{s.id}: incident on control line {line}")
                continue
            if len(hits) != 1:
                problems.append(f"{s.id} {line}: {len(hits)} incidents overlap the window")
                continue
            i = hits[0]
            start_off = i["window_start_utc"] - s.start
            end_ok = (
                abs(i["window_end_utc"] - s.end) <= INCIDENT_END_TOL
                or s.start <= i["window_end_utc"] <= s.end
            )
            if abs(start_off) > INCIDENT_START_TOL[s.id] or not end_ok:
                problems.append(
                    f"{s.id} {line}: {i['incident_id']} h{sim_h(e, i['window_start_utc']):.1f}-"
                    f"{sim_h(e, i['window_end_utc']):.1f} vs window h{sim_h(e, s.start):g}-"
                    f"{sim_h(e, s.end):g}"
                )
                continue
            pairs.append((s, i))
    matched = {i["incident_id"] for _, i in pairs}
    extra = [
        f"{i['incident_id']} (h{sim_h(e, i['window_start_utc']):.1f})"
        for i in incidents
        if i["incident_id"] not in matched
    ]
    if extra:
        problems.append(f"incidents outside the scenarios: {', '.join(extra)}")
    if problems:
        raise CheckFailed("; ".join(problems))
    return pairs


def check_incidents(e: Expect) -> str:
    """Every scenario is detected on each affected line and nowhere else, and every incident has
    evidence for every line, with unique evidence ids."""
    pairs = match_incidents(e)
    details = []
    for s, i in pairs:
        evidence = data(gold.fetch_incident_evidence(dwh_dsn(), i["incident_id"]))
        ids = [r["evidence_id"] for r in evidence]
        lines = {r["line_code"] for r in evidence}
        if set(e.lines) - lines or len(ids) != len(set(ids)):
            raise CheckFailed(
                f"{i['incident_id']}: evidence for {sorted(lines)}, {len(ids)} rows, "
                f"{len(set(ids))} unique ids"
            )
        details.append(
            f"{s.id} {i['line_code']} h{sim_h(e, i['window_start_utc']):.1f}-"
            f"{sim_h(e, i['window_end_utc']):.1f} ({i['triggers']}, {len(ids)} rows)"
        )
    return f"{len(pairs)} incident(s), none elsewhere: " + "; ".join(details)


def check_incident_report(e: Expect) -> str:
    """The template report of every matched incident is grounded (0 validator problems), ranks
    the true cause category first and rules out the distractor category."""
    from smt_trace.report.template import build_report, ruled_out_categories, top_category
    from smt_trace.report.validator import validate

    runs = data(gold.fetch_latest_dbt_run(dwh_dsn()))
    details = []
    for s, i in match_incidents(e):
        evidence = data(gold.fetch_incident_evidence(dwh_dsn(), i["incident_id"]))
        claims = build_report(i, evidence, runs[0] if runs else None)
        problems = validate(claims, evidence)
        top, ruled_out = top_category(claims), ruled_out_categories(claims)
        if problems or top != s.cause_category or s.distractor_category not in ruled_out:
            raise CheckFailed(
                f"{i['incident_id']} ({s.id}): top {top}, expected {s.cause_category}; ruled out "
                f"{sorted(ruled_out)}, expected {s.distractor_category}; problems {problems[:3]}"
            )
        details.append(f"{s.id} {i['line_code']} {top} (ruled out {s.distractor_category})")
    return f"{len(details)} report(s), 0 validator problems: " + "; ".join(details)


BI_TABLES = (
    "bi_spc_series",
    "bi_timeline_hourly",
    "bi_batch_qc_summary",
    "bi_capability_windows",
    "bi_incident_evidence",
    "bi_data_quality_summary",
)
BI_SQL = """
select
    (select count(*) from gold.bi_spc_series) as bi_spc_series,
    (select count(*) from gold.spc_points) as spc_points,
    (select coalesce(sum(boards), 0) from gold.bi_timeline_hourly) as timeline_boards,
    (select coalesce(sum(boards_inspected), 0) from gold.bi_timeline_hourly) as timeline_inspected,
    (select coalesce(sum(boards_inspected), 0) from gold.mart_qc_completeness) as inspected,
    (select coalesce(sum(boards), 0) from gold.bi_batch_qc_summary) as batch_boards,
    (select count(*) from gold.bi_capability_windows) as bi_capability_windows,
    (select count(*) from gold.mart_capability) as mart_capability,
    (select count(*) from gold.bi_incident_evidence) as bi_incident_evidence,
    (select count(*) from gold.mart_incident_evidence) as mart_incident_evidence,
    (select count(*) from gold.bi_data_quality_summary) as bi_data_quality_summary,
    (select count(*) from gold.mart_data_quality) as mart_data_quality
"""
BI_COLUMNS_SQL = """
select table_name, count(*) as columns,
       count(*) filter (where data_type = 'uuid') as uuid_columns,
       count(*) filter (where data_type = 'timestamp with time zone') as tz_columns
from information_schema.columns
where table_schema = 'gold' and table_name like 'bi\\_%'
group by table_name
"""


def check_bi_tables(e: Expect) -> str:
    """The Power BI tables exist, hold no UUID or time-zone column (codes and plain UTC
    timestamps only), and reconcile with the marts and facts they flatten."""
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute("set transaction read only")
        shape = {r[0]: r[1:] for r in uow.conn.execute(BI_COLUMNS_SQL).fetchall()}
        missing = [t for t in BI_TABLES if t not in shape]
        if missing:
            raise CheckFailed(f"missing gold tables: {', '.join(missing)} (run dbt build)")
        cur = uow.conn.execute(BI_SQL)
        got = dict(zip([c.name for c in cur.description], cur.fetchone(), strict=True))
    problems = [f"{t} has {u} uuid column(s)" for t, (_, u, _) in shape.items() if u]
    problems += [f"{t} has {z} timestamptz column(s)" for t, (_, _, z) in shape.items() if z]
    pairs = [
        ("bi_spc_series", got["bi_spc_series"], "spc_points", got["spc_points"]),
        ("bi_timeline_hourly boards", got["timeline_boards"], "boards", e.boards_total),
        ("bi_timeline_hourly inspected", got["timeline_inspected"], "QC", got["inspected"]),
        ("bi_batch_qc_summary boards", got["batch_boards"], "boards", e.boards_total),
        (
            "bi_capability_windows",
            got["bi_capability_windows"],
            "mart_capability",
            got["mart_capability"],
        ),
        (
            "bi_incident_evidence",
            got["bi_incident_evidence"],
            "mart_incident_evidence",
            got["mart_incident_evidence"],
        ),
        (
            "bi_data_quality_summary",
            got["bi_data_quality_summary"],
            "mart_data_quality",
            got["mart_data_quality"],
        ),
    ]
    problems += [f"{a} {x} != {b} {y}" for a, x, b, y in pairs if x != y or not x]
    if problems:
        raise CheckFailed("; ".join(problems))
    return (
        f"{len(BI_TABLES)} tables, no uuid or timestamptz column; spc {got['bi_spc_series']}, "
        f"boards {got['timeline_boards']}, capability {got['bi_capability_windows']}, evidence "
        f"{got['bi_incident_evidence']}, checks {got['bi_data_quality_summary']} reconcile"
    )


def check_no_foreign_keys(e: Expect) -> str:
    for name, dsn in (("oltp", oltp_dsn()), ("dwh", dwh_dsn())):
        result = find_foreign_keys(dsn)
        if not result.success:
            raise CheckFailed(f"{name}: {result.message} {result.data or result.error}")
    return "none in OLTP public or DWH bronze/silver/gold/audit"


FAULT_COUNTS_SQL = """
select
    (select count(*) from silver.stg_telemetry) as silver_samples,
    (select count(*) from (select distinct _kafka_partition, _kafka_offset
                           from bronze.telemetry) as offsets) as bronze_messages,
    (select count(*) from silver.stg_telemetry where board_temp_c is null) as null_board_temp_c,
    (select count(*) from silver.stg_telemetry where fan_rpm is null) as null_fan_rpm,
    (select count(*) from gold.fct_qc_inspection where void_pct is null) as null_void_pct,
    (select count(*) from silver.stg_erp_material_batch where supplier is null) as null_supplier
"""


def check_injected_faults(e: Expect) -> str:
    """Duplicates removed by Silver, nulls kept (never filled), counts equal to ground truth.
    Bronze is counted by distinct Kafka offset, so a sink re-read (same offset) is not a fault."""
    with UnitOfWork(dwh_dsn()) as uow:
        cur = uow.conn.execute(FAULT_COUNTS_SQL)
        got = dict(zip([c.name for c in cur.description], cur.fetchone(), strict=True))
    expected_samples = e.boards_total * SAMPLES_PER_BOARD
    duplicates = got["bronze_messages"] - got["silver_samples"]
    problems = []
    if got["silver_samples"] != expected_samples:
        problems.append(f"Silver has {got['silver_samples']} samples, expected {expected_samples}")
    if duplicates != e.faults["duplicate_telemetry"]:
        problems.append(
            f"{duplicates} duplicates removed, expected {e.faults['duplicate_telemetry']}"
        )
    for key in ("null_board_temp_c", "null_fan_rpm", "null_void_pct", "null_supplier"):
        if got[key] != e.faults[key]:
            problems.append(f"{key} {got[key]}, expected {e.faults[key]}")
    if problems:
        raise CheckFailed("; ".join(problems))
    return (
        f"{duplicates} duplicates dropped ({got['bronze_messages']} -> {got['silver_samples']}); "
        f"nulls kept: temp {got['null_board_temp_c']}, fan {got['null_fan_rpm']}, "
        f"void {got['null_void_pct']}, supplier {got['null_supplier']}"
    )


QC_STATE_SQL = """
select
    (select count(*) from gold.fct_qc_inspection) as inspections,
    (select count(*) from gold.fct_qc_inspection where is_late) as late,
    (select min(lateness_min) from gold.fct_qc_inspection where is_late) as late_min,
    (select max(lateness_min) from gold.fct_qc_inspection where is_late) as late_max,
    (select coalesce(sum(boards_reflowed), 0) from gold.mart_qc_completeness) as reflowed,
    (select coalesce(sum(boards_inspected), 0) from gold.mart_qc_completeness) as inspected,
    (select count(*) from gold.mart_qc_completeness where completeness_pct < 100) as hours_short
"""


def qc_state() -> dict:
    with UnitOfWork(dwh_dsn()) as uow:
        cur = uow.conn.execute(QC_STATE_SQL)
        return dict(zip([c.name for c in cur.description], cur.fetchone(), strict=True))


def check_late_qc(e: Expect) -> str:
    """Every late record arrived through the incremental facts: one inspection per board,
    `is_late` count equal to ground truth, delays 2-12 h, and every reflow hour 100 % complete."""
    got = qc_state()
    late = e.faults["late_qc"]
    problems = []
    if got["inspections"] != e.boards_total:
        problems.append(f"{got['inspections']} inspections, expected {e.boards_total}")
    if got["late"] != late:
        problems.append(f"{got['late']} late inspections, expected {late}")
    elif late and not (
        LATE_QC_MIN_DELAY_MIN <= got["late_min"] and got["late_max"] <= LATE_QC_MAX_DELAY_MIN
    ):
        problems.append(f"late delays {got['late_min']}-{got['late_max']} min, expected 120-720")
    if got["reflowed"] != e.boards_total or got["hours_short"]:
        problems.append(
            f"completeness: {got['inspected']}/{got['reflowed']} boards, "
            f"{got['hours_short']} hour(s) below 100 %"
        )
    if problems:
        raise CheckFailed("; ".join(problems))
    return (
        f"{late} late records arrived ({got['late_min']:.0f}-{got['late_max']:.0f} min late); "
        f"{got['inspected']}/{got['reflowed']} boards inspected, every hour 100 %"
    )


def check_held_state(e: Expect) -> str:
    """After a --hold-late replay: exactly the late records are missing from Gold."""
    got = qc_state()
    expected = e.boards_total - e.faults["late_qc"]
    if (got["inspections"], got["inspected"], got["late"]) != (expected, expected, 0):
        raise SetupError(
            f"held state: {got['inspections']} inspections, {got['inspected']} boards inspected, "
            f"{got['late']} late; expected {expected}, {expected}, 0"
        )
    return (
        f"held state: {got['inspected']}/{got['reflowed']} boards inspected "
        f"({100 * got['inspected'] / got['reflowed']:.2f} %), {got['hours_short']} hours < 100 %"
    )


def check_incremental_equals_full(e: Expect) -> str:
    """The incremental facts hold exactly the rows a full rebuild would produce. The full-refresh
    SQL is compiled in the Airflow container and compared read-only (EXCEPT ALL, both ways)."""
    out = subprocess.run(
        ["docker", "compose", "exec", "-T", "airflow", DBT, "compile", "--full-refresh"]
        + ["--select", *INCREMENTAL_FACTS, "--target-path", COMPARE_TARGET]
        + ["--log-path", "/tmp/dbt/e2e-logs"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise CheckFailed(f"dbt compile failed: {out.stdout.strip()[-300:]}")
    details = []
    for model in INCREMENTAL_FACTS:
        path = f"{COMPARE_TARGET}/compiled/smt_trace/models/gold/{model}.sql"
        compiled = subprocess.run(
            ["docker", "compose", "exec", "-T", "airflow", "cat", path],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        query = sql.SQL(
            "select (select count(*) from ({full}\n except all select * from {table}) as a),"
            " (select count(*) from (select * from {table} except all ({full}\n)) as b),"
            " (select count(*) from {table})"
        ).format(full=sql.SQL(compiled), table=sql.Identifier("gold", model))
        with UnitOfWork(dwh_dsn()) as uow:
            uow.conn.execute("set transaction read only")
            missing, extra, rows = uow.conn.execute(query).fetchone()
        if missing or extra:
            raise CheckFailed(f"{model}: {missing} rows missing, {extra} extra vs a full rebuild")
        details.append(f"{model} {rows}")
    return f"identical to a full rebuild: {', '.join(details)} rows"


BRONZE_SOURCES = (
    "telemetry",
    "mes_production",
    "qc_inspection",
    "recipe",
    "erp_material_batch",
    "maintenance_log",
)


def bronze_redeliveries() -> dict[str, int]:
    """Bronze rows minus distinct Kafka offsets per source: sink re-reads, not injected faults."""
    query = sql.SQL(" union all ").join(
        sql.SQL(
            "select {name} as source, count(*) - count(distinct (_kafka_partition, _kafka_offset))"
            " from {table}"
        ).format(name=sql.Literal(source), table=sql.Identifier("bronze", source))
        for source in BRONZE_SOURCES
    )
    with UnitOfWork(dwh_dsn()) as uow:
        return dict(uow.conn.execute(query).fetchall())


def check_data_quality_mart(e: Expect) -> str:
    """gold.mart_data_quality equals ground truth: duplicates Silver dropped (injected ones plus
    any sink re-reads), nulls, late records, completeness, and a freshness row per source."""
    rows = data(gold.fetch_data_quality(dwh_dsn()))
    got = {(r["source"], r["check_name"]): r for r in rows}
    redelivered = bronze_redeliveries()
    expected = {
        (source, "duplicate_rows"): redelivered[source]
        + (e.faults["duplicate_telemetry"] if source == "telemetry" else 0)
        for source in BRONZE_SOURCES
    }
    expected |= {
        ("telemetry", "null_board_temp_c"): e.faults["null_board_temp_c"],
        ("telemetry", "null_fan_rpm"): e.faults["null_fan_rpm"],
        ("qc_inspection", "null_void_pct"): e.faults["null_void_pct"],
        ("erp_material_batch", "null_supplier"): e.faults["null_supplier"],
        ("qc_inspection", "late_records"): e.faults["late_qc"],
        ("qc_inspection", "completeness"): e.boards_total,
    }
    problems = [
        f"{source}/{check} {got.get((source, check), {}).get('observed_n')}, expected {value}"
        for (source, check), value in expected.items()
        if got.get((source, check), {}).get("observed_n") != value
    ]
    completeness = got.get(("qc_inspection", "completeness"), {})
    if completeness.get("total_n") != e.boards_total:
        problems.append(f"completeness over {completeness.get('total_n')} boards")
    stale = [
        source
        for source in BRONZE_SOURCES
        if not got.get((source, "freshness"), {}).get("last_loaded_at")
        or not got.get((source, "freshness"), {}).get("last_business_utc")
    ]
    if stale:
        problems.append(f"no freshness timestamps for {stale}")
    if problems:
        raise CheckFailed("; ".join(problems))
    telemetry = got[("telemetry", "duplicate_rows")]
    return (
        f"{len(rows)} checks match: telemetry duplicates {telemetry['observed_n']} "
        f"({telemetry['pct']:.2f} %), late {e.faults['late_qc']}, completeness 100 %, "
        f"freshness for {len(BRONZE_SOURCES)} sources"
    )


def check_dbt_test_runs(e: Expect) -> str:
    """The on-run-end hook recorded the runs: the newest `build` and the newest Airflow run both
    passed, with counts that add up."""
    runs = data(gold.fetch_dbt_test_runs(dwh_dsn(), 50))
    build = next((r for r in runs if r["command"] == "build"), None)
    airflow_run = next((r for r in runs if r["dag_run_id"]), None)
    if build is None or airflow_run is None:
        raise CheckFailed("no dbt build (or no Airflow run) recorded in gold.mart_dbt_test_run")
    for run in (build, airflow_run):
        parts = sum(run[f"tests_{s}"] for s in ("pass", "warn", "fail", "error", "skipped"))
        if run["status"] != "pass" or run["tests_total"] <= 0 or parts != run["tests_total"]:
            raise CheckFailed(
                f"run {run['dag_run_id'] or run['invocation_id']}: status {run['status']}, "
                f"{parts} of {run['tests_total']} tests counted, failed {run['failed_tests']}"
            )
    return (
        f"{len(runs)} runs recorded; newest build pass ({build['tests_total']} tests); "
        f"newest Airflow run {airflow_run['dag_run_id']} pass"
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dashboard_running() -> bool:
    out = subprocess.run(
        ["docker", "compose", "ps", "--status", "running", "--services"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    return "dashboard" in out.stdout.split()


def check_dashboard(e: Expect) -> str:
    """The Streamlit app renders every tab against Gold (AppTest on the host, no container). The
    optional container (profile dev-ui) is checked over HTTP, with its deployed code, only when it
    is running."""
    container = (
        check_dashboard_container()
        if dashboard_running()
        else ("container not running (dev-ui profile): HTTP checks skipped")
    )

    from streamlit.testing.v1 import AppTest  # dev dependency; imported only for this check

    at = AppTest.from_file(str(REPO / "dashboard" / "app.py"), default_timeout=120)
    at.run()
    if at.exception:
        raise CheckFailed(f"app raised: {at.exception[0].value}")
    if at.error:
        raise CheckFailed(f"app shows an error: {at.error[0].value}")
    tabs = [t.label for t in at.tabs]
    return f"AppTest: {len(tabs)} tabs, no errors; {container}"


def check_dashboard_container() -> str:
    with urllib.request.urlopen(f"{DASHBOARD_URL}/_stcore/health", timeout=10) as r:
        health = r.read().decode()
        if r.status != 200 or health.strip() != "ok":
            raise CheckFailed(f"health returned {r.status} {health!r}")
    with urllib.request.urlopen(f"{DASHBOARD_URL}/", timeout=10) as r:
        page = r.read().decode()
        if r.status != 200 or "Streamlit" not in page:
            raise CheckFailed(f"GET / returned {r.status} without the Streamlit shell")

    script = (
        "import hashlib, sys\n"
        "for p in sys.argv[1:]:\n"
        "    print(hashlib.sha256(open(p, 'rb').read()).hexdigest())\n"
    )
    out = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "dashboard",
            "/app/.venv/bin/python",
            "-c",
            script,
            *DEPLOYED_FILES.values(),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise CheckFailed(f"cannot read the deployed files: {out.stderr.strip()[-200:]}")
    stale = [
        local
        for local, remote in zip(DEPLOYED_FILES, out.stdout.split(), strict=True)
        if _sha256(REPO / local) != remote
    ]
    if stale:
        raise CheckFailed(
            f"dashboard image is stale ({', '.join(stale)}): "
            "docker compose --profile dev-ui build dashboard && "
            "docker compose --profile dev-ui up -d --wait dashboard"
        )
    return "container: health ok, page 200, deployed code matches repo"


CHECKS: list[tuple[str, Callable[[Expect], str]]] = [
    ("pipeline complete", check_pipeline_complete),
    ("spc_limits frozen", check_spc_limits),
    ("S1 window, affected line", check_affected_window),
    ("S1 window, control line", check_control_window),
    ("capability (Cpk)", check_capability),
    ("shared batch ruled out", check_shared_batch),
    ("S2 shared paste batch", check_s2_quarantined_batch),
    ("S3 fan drift and repair", check_s3_fan_drift),
    ("incidents match scenarios", check_incidents),
    ("incident report grounded", check_incident_report),
    ("injected faults handled", check_injected_faults),
    ("late QC and completeness", check_late_qc),
    ("incremental = full rebuild", check_incremental_equals_full),
    ("data quality mart", check_data_quality_mart),
    ("dbt test results recorded", check_dbt_test_runs),
    ("Power BI tables (gold.bi_*)", check_bi_tables),
    ("no foreign keys", check_no_foreign_keys),
    ("dashboard", check_dashboard),
]


def run_checks(e: Expect) -> int:
    results = []  # (name, "PASS" | "FAIL" | "SKIP", detail)
    for name, check in CHECKS:
        try:
            results.append((name, "PASS", check(e)))
        except CheckSkipped as exc:
            results.append((name, "SKIP", str(exc)))
        except CheckFailed as exc:
            results.append((name, "FAIL", str(exc)))
        except Exception as exc:  # anything unexpected is a failure with its message
            results.append((name, "FAIL", f"{type(exc).__name__}: {exc}"))

    width = max(len(name) for name, _, _ in results)
    print(
        f"\nsmoke_e2e ({e.preset}): S1 window {e.window_start:%Y-%m-%d %H:%M} - "
        f"{e.window_end:%H:%M} UTC, affected {e.affected}, control {e.control}"
    )
    for label, s in (("S2", e.s2), ("S3", e.s3)):
        if s is not None:
            print(
                f"  {label} window h{sim_h(e, s.start):g}-{sim_h(e, s.end):g}, affected "
                f"{', '.join(s.affected)}, control {', '.join(s.control) or 'none'}"
            )
    print()
    print(f"{'CHECK'.ljust(width)}  RESULT  DETAIL")
    print(f"{'-' * width}  ------  {'-' * 40}")
    for name, state, detail in results:
        print(f"{name.ljust(width)}  {state:6}  {detail}")
    failed = sum(1 for _, state, _ in results if state == "FAIL")
    skipped = sum(1 for _, state, _ in results if state == "SKIP")
    ran = len(results) - skipped
    notes = [f"{failed} failed"] * bool(failed) + [f"{skipped} skipped"] * bool(skipped)
    print(
        f"\n{'PASSED' if not failed else 'FAILED'} {ran - failed}/{ran}"
        + (f" ({', '.join(notes)})" if notes else "")
    )
    return 1 if failed else 0


# --- --reset -----------------------------------------------------------------------------------


def step(title: str, cmd: list[str]) -> None:
    print(f"\n==> {title}: {' '.join(cmd)}", flush=True)
    if subprocess.run(cmd, cwd=REPO, check=False).returncode != 0:
        raise SetupError(f"step failed: {title}")


def airflow(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", "exec", "-T", "airflow", "airflow", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )


def wait_for_dag_run(run_id: str) -> None:
    """Trigger a run with a known id and wait until it succeeded. It may queue behind a
    scheduled run (max_active_runs=1); a run that started earlier may have seen a partial lake."""
    print(
        f"\n==> trigger smt_pipeline run {run_id} and wait (up to {DAG_RUN_TIMEOUT_S // 60} min)",
        flush=True,
    )
    if airflow("dags", "trigger", "smt_pipeline", "-r", run_id).returncode != 0:
        raise SetupError("could not trigger smt_pipeline")
    deadline = time.monotonic() + DAG_RUN_TIMEOUT_S
    state = None
    while time.monotonic() < deadline:
        out = airflow("dags", "list-runs", "smt_pipeline", "-o", "json")
        line = next((x for x in out.stdout.splitlines() if x.startswith("[")), "[]")
        run = next((r for r in json.loads(line) if r["run_id"] == run_id), None)
        new_state = run["state"] if run else None
        if new_state != state:
            print(f"    run state: {new_state}", flush=True)
            state = new_state
        if state == "success":
            return
        if state == "failed":
            raise SetupError(f"DAG run {run_id} failed: see its task logs in the Airflow UI")
        time.sleep(10)
    raise SetupError(f"DAG run {run_id} did not finish in {DAG_RUN_TIMEOUT_S // 60} min")


def reset_and_replay(preset: str) -> None:
    print("WARNING: --reset runs `docker compose down -v` and DELETES all local data.", flush=True)
    started = time.monotonic()
    py = sys.executable
    # --profile dev-ui also removes the optional dashboard container if it runs.
    step("reset volumes", ["docker", "compose", "--profile", "dev-ui", "down", "-v"])
    step("build images", ["docker", "compose", "build", "airflow", "lake-sink", "simulator"])
    step("start the stack", ["docker", "compose", "up", "-d", "--wait"])
    step("register Debezium", [py, "scripts/register_connector.py"])
    step(
        "unpause the DAG",
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "airflow",
            "airflow",
            "dags",
            "unpause",
            "smt_pipeline",
        ],
    )
    simulator = ["docker", "compose", "run", "--rm", "simulator", "--preset", preset]
    step("replay the preset, late QC held back", [*simulator, "--hold-late"])
    step("lake complete", [py, "scripts/check_lake.py", "--wait", "180"])
    wait_for_dag_run(f"smoke_e2e__{datetime.now(UTC):%Y%m%dT%H%M%S}")
    print(f"    {check_held_state(expectations(preset))}", flush=True)
    step("release the late QC records", [*simulator, "--release-late"])
    step("lake complete", [py, "scripts/check_lake.py", "--wait", "180"])
    wait_for_dag_run(f"smoke_e2e__{datetime.now(UTC):%Y%m%dT%H%M%S}_late")
    print(f"\nreset and replay took {(time.monotonic() - started) / 60:.1f} min", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preset", choices=["smoke", "full"], default="smoke")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="DELETE all local data, rebuild, replay the preset, run the DAG",
    )
    args = parser.parse_args()
    try:
        dwh_dsn()
        oltp_dsn()
        s3_settings()
    except RuntimeError as exc:
        print(f"setup error: {exc}\nrun: uv run --env-file .env python scripts/smoke_e2e.py")
        return 2
    try:
        if args.reset:
            reset_and_replay(args.preset)
    except SetupError as exc:
        print(f"\nsetup error: {exc}")
        return 2
    return run_checks(expectations(args.preset))


if __name__ == "__main__":
    sys.exit(main())
