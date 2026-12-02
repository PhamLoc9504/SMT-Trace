"""SMT-Trace dashboard: SPC, root-cause timeline, capability, data quality and incident evidence
with a grounded report, from Gold only.

Run: `streamlit run dashboard/app.py` (container `dashboard`, http://127.0.0.1:8501).
No SQL here: every query is a service function in smt_trace.services.gold.
"""

from typing import Any

import charts
import streamlit as st

from smt_trace.common.config import dwh_dsn, llm_settings
from smt_trace.common.result import ResultObject
from smt_trace.report.llm import llm_report
from smt_trace.report.template import SECTIONS, build_report
from smt_trace.services import gold

METRICS = {
    "peak_temp_c": "Peak temperature (°C)",
    "tal_s": "Time above liquidus (s)",
    "soak_time_s": "Soak time (s)",
    "ramp_rate_c_per_s": "Ramp rate (°C/s)",
}

st.set_page_config(page_title="SMT-Trace", page_icon="📈", layout="wide")


@st.cache_data(ttl=60, show_spinner=False)
def _cached(name: str, *args: Any) -> ResultObject:
    return getattr(gold, name)(dwh_dsn(), *args)


def load(name: str, *args: Any) -> ResultObject:
    """Call a Gold service through a 60 s cache. Failures are not kept in the cache."""
    result = _cached(name, *args)
    if not result.success:
        _cached.clear()
    return result


def rows(result: ResultObject, empty: str) -> list[dict] | None:
    """Rows to draw, or None after showing an explicit error or empty state."""
    if not result.success:
        st.error(f"{result.message}: {result.error}")
        return None
    if not result.data:
        st.info(empty)
        return None
    return result.data


def theme_mode() -> str:
    theme = getattr(st.context, "theme", None)
    return "dark" if getattr(theme, "type", None) == "dark" else "light"


def pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f} %" if whole else "–"


def spc_tab(metric: str, mode: str) -> None:
    st.caption(
        "One point per reliable board. Control limits are frozen from the baseline window and "
        "stay in force across recipe changes. Spec limits are illustrative SAC305 values."
    )
    points = rows(load("fetch_spc_points", metric), "No SPC points yet: run the pipeline.")
    if points is None:
        return
    limits_result = load("fetch_spc_limits")
    spec_result = load("fetch_spec_limits")
    recipe_result = load("fetch_recipe_versions")
    for result in (limits_result, spec_result, recipe_result):
        if not result.success:
            st.error(f"{result.message}: {result.error}")
    limits = {r["line_code"]: r for r in limits_result.data if r["metric_name"] == metric}
    spec = next((r for r in spec_result.data if r["metric_name"] == metric), None)

    for line_code in sorted({p["line_code"] for p in points}):
        series = [p for p in points if p["line_code"] == line_code]
        n = len(series)
        n_rule_1 = sum(1 for p in series if p["rule_1"])
        n_signal = sum(1 for p in series if p["is_signal"])
        cols = st.columns(4)
        cols[0].metric(f"{line_code} · points", n)
        cols[1].metric("Rule 1 (beyond 3σ)", n_rule_1, help=pct(n_rule_1, n) + " of points")
        cols[2].metric("Any rule 1-4", pct(n_signal, n))
        line_limits = limits.get(line_code)
        cols[3].metric(
            "Baseline n (frozen)",
            line_limits["baseline_n"] if line_limits else "–",
            help="Points in the baseline window the limits were computed from.",
        )
        if line_limits is None:
            st.info(f"No frozen control limits for {line_code} yet; values are shown without them.")
        changes = [
            r for r in recipe_result.data if r["line_code"] == line_code and r["recipe_version"] > 1
        ]
        st.plotly_chart(
            charts.spc_figure(series, line_limits, spec, changes, line_code, METRICS[metric], mode),
            key=f"spc-{line_code}-{metric}",
        )

    with st.expander("Frozen control limits (gold.spc_limits)"):
        st.dataframe([r for r in limits_result.data if r["metric_name"] == metric], hide_index=True)


def timeline_tab(metric: str, mode: str) -> None:
    st.caption(
        "Recipe versions (dim_recipe, SCD2), the material batch each line used "
        "(fct_board_reflow ⋈ dim_material_batch), maintenance events, QC results and the oven "
        "fan speed (fct_board_reflow.mean_fan_rpm) on one simulated-time axis (UTC)."
    )
    recipes = load("fetch_recipe_versions")
    usage = load("fetch_batch_usage")
    maintenance = load("fetch_maintenance")
    qc = load("fetch_qc_hourly")
    fan = load("fetch_fan_hourly")
    failed = [r for r in (recipes, usage, maintenance, qc, fan) if not r.success]
    for result in failed:
        st.error(f"{result.message}: {result.error}")
    if failed:
        return
    if not (recipes.data or usage.data or qc.data):
        st.info("No recipe, batch or QC data in Gold yet: run the pipeline.")
        return
    st.plotly_chart(
        charts.timeline_figure(recipes.data, usage.data, maintenance.data, qc.data, fan.data, mode),
        key="timeline",
    )

    left, right = st.columns(2)
    with left:
        st.subheader("SPC signal rate by recipe version and batch")
        st.caption(f"Metric: {METRICS[metric]}. Compare the same batch across lines.")
        factors = rows(load("fetch_factor_signal_rates", metric), "No SPC points yet.")
        if factors:
            st.dataframe(
                factors,
                hide_index=True,
                column_config={
                    "mean": st.column_config.NumberColumn(format="%.2f"),
                    "rule_1_pct": st.column_config.NumberColumn("rule 1 %", format="%.1f"),
                    "signal_pct": st.column_config.NumberColumn("any rule %", format="%.1f"),
                    "first_reflow_utc": st.column_config.DatetimeColumn(format="MM-DD HH:mm"),
                    "last_reflow_utc": st.column_config.DatetimeColumn(format="MM-DD HH:mm"),
                },
            )
    with right:
        st.subheader("Batches used by more than one line")
        shared = [u for u in usage.data if u["lines_using_batch"] > 1]
        if shared:
            st.dataframe(
                shared,
                hide_index=True,
                column_config={
                    "first_reflow_utc": st.column_config.DatetimeColumn(format="MM-DD HH:mm"),
                    "last_reflow_utc": st.column_config.DatetimeColumn(format="MM-DD HH:mm"),
                },
            )
        else:
            st.info("No batch was used on more than one line.")
        st.subheader("QC by line and batch")
        st.caption(
            "Compare the same batch across lines. Paste defects: solder balls, excess voiding."
        )
        qc_batches = rows(load("fetch_qc_by_batch"), "No QC results yet.")
        if qc_batches:
            st.dataframe(
                qc_batches,
                hide_index=True,
                column_order=[
                    "line_code",
                    "batch_code",
                    "current_status",
                    "lines_using_batch",
                    "boards_inspected",
                    "defect_pct",
                    "paste_defects",
                    "mean_void_pct",
                    "first_reflow_utc",
                    "last_reflow_utc",
                ],
                column_config={
                    "defect_pct": st.column_config.NumberColumn("defect %", format="%.1f"),
                    "mean_void_pct": st.column_config.NumberColumn("mean void %", format="%.1f"),
                    "first_reflow_utc": st.column_config.DatetimeColumn(format="MM-DD HH:mm"),
                    "last_reflow_utc": st.column_config.DatetimeColumn(format="MM-DD HH:mm"),
                },
            )
        with st.expander("Batch status history (gold.dim_material_batch)"):
            batches = rows(load("fetch_batch_versions"), "No material batches yet.")
            if batches:
                st.dataframe(batches, hide_index=True)
        with st.expander("Maintenance events (gold.fct_maintenance_event)"):
            if maintenance.data:
                st.dataframe(maintenance.data, hide_index=True)
            else:
                st.info("No maintenance events.")


def capability_tab(metric: str, mode: str) -> None:
    st.caption(
        "Cp/Cpk per recipe window: a new window starts at every recipe change on any line, so "
        "both lines are compared over the same time. Within-window sigma = MR̄ / 1.128. No "
        "value below 25 points. Spec limits are illustrative, not mandated by IPC-7530."
    )
    capability = rows(load("fetch_capability"), "No capability rows yet: run the pipeline.")
    if capability is None:
        return
    selected = [r for r in capability if r["metric_name"] == metric]
    if not selected:
        st.info(f"No capability rows for {METRICS[metric]}.")
        return

    for line_code in sorted({r["line_code"] for r in selected}):
        mine = sorted(
            (r for r in selected if r["line_code"] == line_code), key=lambda r: r["window_seq"]
        )
        first = mine[0]["cpk"]
        st.markdown(f"**{line_code}** · Cpk per window")
        cols = st.columns(len(mine))
        for col, r in zip(cols, mine, strict=True):
            delta = None
            if r["cpk"] is not None and first is not None and r is not mine[0]:
                delta = f"{r['cpk'] - first:+.2f} vs W1"
            col.metric(
                f"{charts.window_label(r)} · v{r['recipe_version']}",
                f"{r['cpk']:.2f}" if r["cpk"] is not None else "–",
                delta=delta,
                help=f"n = {r['sample_n']}, mean {r['mean']:.2f}, sigma {r['sigma'] or 0:.3f}"
                + ("" if r["cpk"] is not None else " (fewer than 25 points)"),
            )

    st.plotly_chart(charts.capability_figure(selected, METRICS[metric], mode), key=f"cap-{metric}")
    st.dataframe(
        [{"window": charts.window_label(r), **r} for r in selected],
        hide_index=True,
        column_order=[
            "line_code",
            "window",
            "recipe_version",
            "peak_setpoint_c",
            "sample_n",
            "mean",
            "sigma",
            "lsl",
            "usl",
            "cp",
            "cpu",
            "cpl",
            "cpk",
        ],
        column_config={
            "mean": st.column_config.NumberColumn(format="%.2f"),
            "sigma": st.column_config.NumberColumn(format="%.3f"),
        },
    )


def ago(minutes: float | None) -> str:
    if minutes is None:
        return "–"
    return f"{minutes:.0f} min ago" if minutes < 120 else f"{minutes / 60:.1f} h ago"


def check_metric(col: Any, label: str, row: dict | None, as_pct: bool = False) -> None:
    """One data quality check as a metric tile: the count (or the percentage) and its context."""
    if row is None:
        col.metric(label, "–")
        return
    value = f"{row['pct']:.2f} %" if as_pct else f"{row['observed_n']:,}"
    col.metric(
        label,
        value,
        help=f"{row['observed_n']:,} of {row['total_n']:,}. {row['check_description']}.",
    )


def data_quality_tab() -> None:
    st.caption(
        "Checks computed by dbt on every pipeline run from Bronze, Silver and Gold "
        "(gold.mart_data_quality), and the outcome of every recorded dbt build or test "
        "(gold.mart_dbt_test_run). Business times are simulated UTC; load times and ages are "
        "wall clock."
    )
    runs = rows(load("fetch_dbt_test_runs"), "No dbt run recorded yet: run the pipeline.")
    if runs:
        last = runs[0]
        show = {"pass": st.success, "warn": st.warning}.get(last["status"], st.error)
        show(
            f"Latest dbt {last['command']}: **{last['status'].upper()}** · "
            f"{last['tests_pass']}/{last['tests_total']} tests passed, {last['tests_warn']} warn, "
            f"{last['tests_fail']} fail, {last['tests_error']} error, "
            f"{last['tests_skipped']} skipped, {last['nodes_error']} node errors · "
            f"finished {ago(last['age_min'])} · {last['dag_run_id'] or 'run outside Airflow'}"
        )
        if last["failed_tests"]:
            st.markdown("\n".join(f"- `{name}`" for name in last["failed_tests"]))

    checks = rows(load("fetch_data_quality"), "No data quality checks yet: run the pipeline.")
    if checks is None:
        return
    by_key = {(r["source"], r["check_name"]): r for r in checks}
    cols = st.columns(4)
    check_metric(cols[0], "QC completeness", by_key.get(("qc_inspection", "completeness")), True)
    check_metric(cols[1], "Late QC records", by_key.get(("qc_inspection", "late_records")))
    check_metric(
        cols[2], "Telemetry duplicates dropped", by_key.get(("telemetry", "duplicate_rows"))
    )
    check_metric(cols[3], "Null temperatures", by_key.get(("telemetry", "null_board_temp_c")))

    st.subheader("Checks per source")
    st.dataframe(
        [r for r in checks if r["check_name"] != "freshness"],
        hide_index=True,
        column_order=["source", "check_name", "observed_n", "total_n", "pct", "check_description"],
        column_config={
            "check_name": "check",
            "observed_n": st.column_config.NumberColumn("observed"),
            "total_n": st.column_config.NumberColumn("of"),
            "pct": st.column_config.NumberColumn("%", format="%.2f"),
            "check_description": "what it counts",
        },
    )

    st.subheader("Freshness")
    st.dataframe(
        [r for r in checks if r["check_name"] == "freshness"],
        hide_index=True,
        column_order=["source", "last_business_utc", "last_loaded_at", "load_age_min", "total_n"],
        column_config={
            "last_business_utc": st.column_config.DatetimeColumn(
                "newest business time (simulated)", format="YYYY-MM-DD HH:mm"
            ),
            "last_loaded_at": st.column_config.DatetimeColumn(
                "newest load (wall clock)", format="YYYY-MM-DD HH:mm:ss"
            ),
            "load_age_min": st.column_config.NumberColumn("load age (min)", format="%.1f"),
            "total_n": st.column_config.NumberColumn("Bronze rows"),
        },
    )

    if runs:
        with st.expander(f"Recent dbt runs (gold.mart_dbt_test_run, newest {len(runs)})"):
            st.dataframe(
                runs,
                hide_index=True,
                column_order=[
                    "finished_at",
                    "status",
                    "command",
                    "dag_run_id",
                    "tests_total",
                    "tests_pass",
                    "tests_warn",
                    "tests_fail",
                    "tests_error",
                    "tests_skipped",
                    "nodes_error",
                    "elapsed_s",
                    "failed_tests",
                ],
                column_config={
                    "finished_at": st.column_config.DatetimeColumn(
                        "finished (wall clock)", format="YYYY-MM-DD HH:mm:ss"
                    ),
                },
            )


METRIC_CATEGORIES = {
    "process": "Process (SPC points, reliable boards)",
    "equipment": "Equipment",
    "quality": "Quality (QC by the board's reflow time)",
}
SECTION_TITLES = {
    "summary": "Summary",
    "hypotheses": "Ranked hypotheses",
    "evidence": "Evidence",
    "ruled_out": "Ruled out",
    "data_gaps": "Data gaps",
    "next_checks": "Next checks",
}


def fmt(value: Any) -> str:
    if value is None:
        return "–"
    return f"{value:.2f}" if isinstance(value, float) else str(value)


def incident_label(i: dict) -> str:
    return (
        f"{i['incident_id']} · {i['line_code']} · {i['window_start_utc']:%m-%d %H:%M} → "
        f"{i['window_end_utc']:%m-%d %H:%M} · {i['triggers']} · {i['status']}"
    )


def side_by_side(evidence: list[dict], category: str) -> list[dict]:
    """One row per metric; per line its baseline, incident, delta and n (affected lines first)."""
    table: dict[str, dict] = {}
    for r in sorted(evidence, key=lambda r: (r["scope"] != "affected", r["line_code"])):
        if r["category"] != category:
            continue
        row = table.setdefault(r["metric_name"], {"metric": r["metric_name"], "unit": r["unit"]})
        head = f"{r['line_code']} ({r['scope']})"
        base, now = fmt(r["baseline_value"]), fmt(r["incident_value"])
        if r["baseline_text"] or r["incident_text"]:  # top defect code: the code and its share
            base = f"{r['baseline_text'] or '–'} {base}"
            now = f"{r['incident_text'] or '–'} {now}"
        row[f"{head} baseline"] = base
        row[f"{head} incident"] = now
        row[f"{head} delta"] = fmt(r["delta"])
        row[f"{head} n"] = f"{fmt(r['baseline_n'])} / {fmt(r['incident_n'])}"
    return list(table.values())


def md(text: str) -> str:
    """Claim text as literal Markdown (metric names hold underscores)."""
    return text.replace("\\", "\\\\").replace("_", "\\_").replace("*", "\\*")


def report_section(incident: dict, evidence: list[dict], dbt_run: dict | None) -> None:
    st.subheader("Investigation report")
    key = f"llm_report:{incident['incident_id']}"
    settings = llm_settings()
    if settings is None:
        st.caption(
            "Template mode: deterministic and offline. Set LLM_BASE_URL and LLM_MODEL to also "
            "ask an OpenAI-compatible LLM."
        )
    elif st.button(
        f"Ask the LLM ({settings.model})",
        key=f"ask:{incident['incident_id']}",
        help="Sends only this incident's Gold evidence rows to LLM_BASE_URL.",
    ):
        with st.spinner("Waiting for the LLM (up to 60 s)..."):
            st.session_state[key] = llm_report(incident, evidence, dbt_run, settings)

    report = st.session_state.get(key)
    if report is None:
        claims = build_report(incident, evidence, dbt_run)
        st.caption("Template report: every number is copied from a cited evidence row.")
    elif report.source == "llm":
        claims = report.claims
        st.info("**LLM output**, validated: every id exists and every number matches a cited row.")
    else:
        claims = report.claims
        st.warning(f"{report.note}. Showing the template report instead.")

    for section in SECTIONS:
        mine = [c for c in claims if c.section == section]
        if not mine:
            continue
        st.markdown(f"**{SECTION_TITLES[section]}**")
        for c in mine:
            st.markdown(f"- {md(c.text)}")
            st.caption(" · ".join(c.evidence_ids) or "no evidence id (missing data)")

    by_id = {r["evidence_id"]: r for r in evidence}
    cited = list(dict.fromkeys(i for c in claims for i in c.evidence_ids if i in by_id))
    if cited:
        chosen = st.selectbox(
            "Show a cited evidence row", cited, key=f"cited:{incident['incident_id']}"
        )
        st.dataframe(
            [{"field": k, "value": fmt(v)} for k, v in by_id[chosen].items()],
            hide_index=True,
        )


def incident_tab() -> None:
    st.caption(
        "Incidents are detected by dbt from Gold data only (gold.mart_incident): SPC rule clusters "
        "on a line and metric, or a QC p-chart above its limit in 2 reflow bins in a row. The "
        "evidence (gold.mart_incident_evidence) compares the baseline window with the incident "
        "window on every line of the product: observations, not verdicts."
    )
    incidents = rows(load("fetch_incidents"), "No incident detected: run the pipeline.")
    if incidents is None:
        return
    by_id = {i["incident_id"]: i for i in incidents}
    chosen = by_id[
        st.selectbox(
            "Incident", list(by_id), format_func=lambda x: incident_label(by_id[x]), key="incident"
        )
    ]
    evidence = rows(
        load("fetch_incident_evidence", chosen["incident_id"]),
        f"No evidence rows for {chosen['incident_id']} yet.",
    )
    if evidence is None:
        return

    latest = load("fetch_latest_dbt_run")
    dbt_run = latest.data[0] if latest.success and latest.data else None
    if not latest.success:
        st.error(f"{latest.message}: {latest.error}")
    elif dbt_run is None:
        st.warning("No dbt run is recorded: this evidence has not been validated by dbt tests.")
    elif dbt_run["status"] != "pass":
        st.warning(
            f"The latest dbt run status is **{dbt_run['status'].upper()}**: some evidence may "
            "fail its tests (see the Data quality tab)."
        )

    completeness = {
        r["line_code"]: r
        for r in evidence
        if r["metric_name"] == "defect_rate_pct" and r["category"] == "quality"
    }
    cols = st.columns(len(completeness) + 1)
    cols[0].metric("Signals", chosen["signal_metrics"].replace(",", ", "))
    for col, (line, r) in zip(cols[1:], sorted(completeness.items()), strict=True):
        col.metric(
            f"QC completeness {line} ({r['scope']})",
            f"{fmt(r['completeness_pct'])} %",
            help="Boards inspected / boards reflowed in the window's reflow hours.",
        )
    first = evidence[0]
    st.caption(
        f"Baseline {first['baseline_start_utc']:%Y-%m-%d %H:%M} → "
        f"{first['baseline_end_utc']:%H:%M} · incident window "
        f"{first['window_start_utc']:%Y-%m-%d %H:%M} → {first['window_end_utc']:%Y-%m-%d %H:%M} "
        "(simulated UTC) · n = baseline / incident."
    )

    for category, title in METRIC_CATEGORIES.items():
        table = side_by_side(evidence, category)
        st.markdown(f"**{title}**")
        if table:
            st.dataframe(table, hide_index=True)
        else:
            st.info(f"No {category} evidence.")

    st.markdown("**Factors starting from 4 h before the onset to the window end**")
    factors = sorted(
        (r for r in evidence if r["category"] in ("recipe", "material", "maintenance")),
        key=lambda r: (r["incident_value"], r["line_code"]),
    )
    if factors:
        st.dataframe(
            factors,
            hide_index=True,
            column_order=[
                "incident_value",
                "category",
                "line_code",
                "scope",
                "metric_name",
                "baseline_text",
                "incident_text",
            ],
            column_config={
                "incident_value": st.column_config.NumberColumn(
                    "min to onset", format="%+.0f", help="Negative = before the incident start"
                ),
                "metric_name": "code",
                "baseline_text": "before",
                "incident_text": "now / what",
            },
        )
    else:
        st.info("No recipe change, batch start or maintenance near this incident.")

    report_section(chosen, evidence, dbt_run)


def main() -> None:
    st.title("SMT-Trace · reflow deviation investigation")
    try:
        dwh_dsn()
    except RuntimeError as exc:
        st.error(f"Warehouse connection is not configured: {exc}")
        st.stop()

    with st.sidebar:
        metric = st.selectbox("Metric", list(METRICS), format_func=METRICS.get)
        if st.button("Refresh data"):
            _cached.clear()
        st.caption("Data: Gold schema of postgres-dwh, cached 60 s. Times are simulated UTC.")

    mode = theme_mode()
    spc, timeline, capability, quality, incidents = st.tabs(
        [
            "SPC charts (I-MR)",
            "Root cause timeline",
            "Capability (Cp/Cpk)",
            "Data quality",
            "Incident evidence",
        ]
    )
    with spc:
        spc_tab(metric, mode)
    with timeline:
        timeline_tab(metric, mode)
    with capability:
        capability_tab(metric, mode)
    with quality:
        data_quality_tab()
    with incidents:
        incident_tab()


main()
