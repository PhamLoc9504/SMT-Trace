"""SMT-Trace dashboard: SPC, root-cause timeline and capability, read from Gold only.

Run: `streamlit run dashboard/app.py` (container `dashboard`, http://127.0.0.1:8501).
No SQL here: every query is a service function in smt_trace.services.gold.
"""

from typing import Any

import charts
import streamlit as st

from smt_trace.common.config import dwh_dsn
from smt_trace.common.result import ResultObject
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
        "(fct_board_reflow ⋈ dim_material_batch), maintenance events and QC results on one "
        "simulated-time axis (UTC)."
    )
    recipes = load("fetch_recipe_versions")
    usage = load("fetch_batch_usage")
    maintenance = load("fetch_maintenance")
    qc = load("fetch_qc_hourly")
    failed = [r for r in (recipes, usage, maintenance, qc) if not r.success]
    for result in failed:
        st.error(f"{result.message}: {result.error}")
    if failed:
        return
    if not (recipes.data or usage.data or qc.data):
        st.info("No recipe, batch or QC data in Gold yet: run the pipeline.")
        return
    st.plotly_chart(
        charts.timeline_figure(recipes.data, usage.data, maintenance.data, qc.data, mode),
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
    spc, timeline, capability = st.tabs(
        ["SPC charts (I-MR)", "Root cause timeline", "Capability (Cp/Cpk)"]
    )
    with spc:
        spc_tab(metric, mode)
    with timeline:
        timeline_tab(metric, mode)
    with capability:
        capability_tab(metric, mode)


main()
