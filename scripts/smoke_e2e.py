"""End-to-end smoke check of Phase 1: the S1 story from Gold and the dashboard.

Usage:
    uv run --env-file .env python scripts/smoke_e2e.py              # check the running stack
    uv run --env-file .env python scripts/smoke_e2e.py --reset      # DELETES all local data, then
                                                                    # replays and checks
    ... --preset full                                               # expectations for `full`

Expectations come from the preset (board counts) and from scenarios/ground_truth.yaml (S1
window, affected and control lines, distractor timing). A verification script may read ground
truth; it never writes it anywhere. Exit code: 0 all checks pass, 1 a check failed, 2 setup or
a reset step failed.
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
# Files whose deployed copy must match the repository (paths inside the dashboard image).
DEPLOYED_FILES = {
    "dashboard/app.py": "/app/dashboard/app.py",
    "dashboard/charts.py": "/app/dashboard/charts.py",
    "src/smt_trace/services/gold.py": "/app/src/smt_trace/services/gold.py",
}
DAG_RUN_TIMEOUT_S = 20 * 60


class CheckFailed(Exception):
    pass


class SetupError(Exception):
    pass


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


def check_no_foreign_keys(e: Expect) -> str:
    for name, dsn in (("oltp", oltp_dsn()), ("dwh", dwh_dsn())):
        result = find_foreign_keys(dsn)
        if not result.success:
            raise CheckFailed(f"{name}: {result.message} {result.data or result.error}")
    return "none in OLTP public or DWH bronze/silver/gold"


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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_dashboard(e: Expect) -> str:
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
            "docker compose build dashboard && docker compose up -d --wait dashboard"
        )

    from streamlit.testing.v1 import AppTest  # dev dependency; imported only for this check

    at = AppTest.from_file(str(REPO / "dashboard" / "app.py"), default_timeout=120)
    at.run()
    if at.exception:
        raise CheckFailed(f"app raised: {at.exception[0].value}")
    if at.error:
        raise CheckFailed(f"app shows an error: {at.error[0].value}")
    tabs = [t.label for t in at.tabs]
    return f"health ok, page 200, deployed code matches repo, AppTest: {len(tabs)} tabs, no errors"


CHECKS: list[tuple[str, Callable[[Expect], str]]] = [
    ("pipeline complete", check_pipeline_complete),
    ("spc_limits frozen", check_spc_limits),
    ("S1 window, affected line", check_affected_window),
    ("S1 window, control line", check_control_window),
    ("capability (Cpk)", check_capability),
    ("shared batch ruled out", check_shared_batch),
    ("injected faults handled", check_injected_faults),
    ("no foreign keys", check_no_foreign_keys),
    ("dashboard", check_dashboard),
]


def run_checks(e: Expect) -> int:
    results = []
    for name, check in CHECKS:
        try:
            results.append((name, True, check(e)))
        except CheckFailed as exc:
            results.append((name, False, str(exc)))
        except Exception as exc:  # anything unexpected is a failure with its message
            results.append((name, False, f"{type(exc).__name__}: {exc}"))

    width = max(len(name) for name, _, _ in results)
    print(
        f"\nsmoke_e2e ({e.preset}): S1 window {e.window_start:%Y-%m-%d %H:%M} - "
        f"{e.window_end:%H:%M} UTC, affected {e.affected}, control {e.control}\n"
    )
    print(f"{'CHECK'.ljust(width)}  RESULT  DETAIL")
    print(f"{'-' * width}  ------  {'-' * 40}")
    for name, ok, detail in results:
        print(f"{name.ljust(width)}  {'PASS' if ok else 'FAIL':6}  {detail}")
    failed = sum(1 for _, ok, _ in results if not ok)
    print(
        f"\n{'PASSED' if not failed else 'FAILED'} "
        f"{len(results) - failed}/{len(results)}" + (f" ({failed} failed)" if failed else "")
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
    step("reset volumes", ["docker", "compose", "down", "-v"])
    step(
        "build images",
        ["docker", "compose", "build", "airflow", "lake-sink", "simulator", "dashboard"],
    )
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
    step("replay the preset", ["docker", "compose", "run", "--rm", "simulator", "--preset", preset])
    step("lake complete", [py, "scripts/check_lake.py", "--wait", "180"])
    wait_for_dag_run(f"smoke_e2e__{datetime.now(UTC):%Y%m%dT%H%M%S}")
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
