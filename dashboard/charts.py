"""Plotly figures built from service rows (lists of dicts). No database access here.

Colors: the two lines take categorical slots 1 and 2 (blue, orange), stepped per light/dark
mode. SPC signals use the reserved status colors and always pair with a distinct marker symbol
and a hover label, so color never carries meaning alone.
"""

from datetime import datetime, timedelta
from typing import Any

import plotly.graph_objects as go
from plotly.subplots import make_subplots

Row = dict[str, Any]

LINE_COLORS = {
    "light": {"SMT-02": "#257de0", "SMT-03": "#f47230"},
    "dark": {"SMT-02": "#338ced", "SMT-03": "#e76624"},
}
FALLBACK_COLOR = {"light": "#666666", "dark": "#9c9c9c"}
INK_SECONDARY = {"light": "#666666", "dark": "#9c9c9c"}
GRID = {"light": "#e7e7e7", "dark": "#303030"}
CRITICAL = "#dc3c3d"
WARNING = "#fbb315"


def line_color(line_code: str, mode: str) -> str:
    return LINE_COLORS[mode].get(line_code, FALLBACK_COLOR[mode])


def window_label(row: Row) -> str:
    start: datetime = row["window_start_utc"]
    end: datetime | None = row["window_end_utc"]
    end_text = f"{end:%H:%M}" if end else "open"
    return f"W{row['window_seq']} · {start:%m-%d %H:%M}–{end_text}"


def _base_layout(fig: go.Figure, mode: str, height: int) -> None:
    fig.update_layout(
        height=height,
        margin={"l": 8, "r": 8, "t": 36, "b": 8},
        hovermode="closest",
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.04, "x": 1, "xanchor": "right"},
        font={"family": 'system-ui, -apple-system, "Segoe UI", sans-serif'},
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID[mode])
    fig.update_yaxes(gridcolor=GRID[mode], gridwidth=1, zeroline=False)


def _left_titles(fig: go.Figure) -> None:
    """Left-align subplot titles (the only annotations right after make_subplots), so they never
    meet the legend at the top right."""
    for annotation in fig.layout.annotations:
        annotation.update(x=0, xanchor="left", font={"size": 13})


def _hline(fig: go.Figure, y: float, text: str, dash: str, color: str, row: int) -> None:
    fig.add_hline(
        y=y,
        line={"width": 1, "dash": dash, "color": color},
        annotation={"text": text, "font": {"size": 11, "color": color}, "xanchor": "left"},
        annotation_position="right",
        row=row,
        col=1,
    )


def spc_figure(
    points: list[Row],
    limits: Row | None,
    spec: Row | None,
    recipe_changes: list[Row],
    line_code: str,
    metric_label: str,
    mode: str,
) -> go.Figure:
    """I chart (with frozen limits, spec limits, recipe changes, signals) above its MR chart."""
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        row_heights=[0.7, 0.3],
        vertical_spacing=0.06,
        subplot_titles=(f"{line_code} · I chart · {metric_label}", "Moving range"),
    )
    _left_titles(fig)
    color = line_color(line_code, mode)
    ink = INK_SECONDARY[mode]
    x = [p["reflow_start_utc"] for p in points]
    custom = [[p["board_code"], p["recipe_version"], p["batch_code"]] for p in points]
    hover = (
        "%{customdata[0]}<br>%{x|%m-%d %H:%M} UTC<br>value %{y:.2f}"
        "<br>recipe v%{customdata[1]} · batch %{customdata[2]}<extra></extra>"
    )
    fig.add_trace(
        go.Scatter(
            x=x,
            y=[p["value"] for p in points],
            mode="lines",
            line={"width": 2, "color": color},
            name=line_code,
            customdata=custom,
            hovertemplate=hover,
        ),
        row=1,
        col=1,
    )

    rule_1 = [p for p in points if p["rule_1"]]
    other = [p for p in points if p["is_signal"] and not p["rule_1"]]
    for subset, name, symbol, marker_color in (
        (rule_1, "Rule 1 (beyond 3σ)", "x", CRITICAL),
        (other, "Rules 2-4", "diamond", WARNING),
    ):
        if subset:
            fig.add_trace(
                go.Scatter(
                    x=[p["reflow_start_utc"] for p in subset],
                    y=[p["value"] for p in subset],
                    mode="markers",
                    marker={"size": 8, "symbol": symbol, "color": marker_color},
                    name=name,
                    customdata=[
                        [p["board_code"], p["recipe_version"], p["batch_code"]] for p in subset
                    ],
                    hovertemplate=f"{name}<br>" + hover,
                ),
                row=1,
                col=1,
            )

    if limits:
        _hline(fig, limits["center"], f"CL {limits['center']:.2f}", "solid", ink, 1)
        _hline(fig, limits["ucl"], f"UCL {limits['ucl']:.2f}", "dash", ink, 1)
        _hline(fig, limits["lcl"], f"LCL {limits['lcl']:.2f}", "dash", ink, 1)
    if spec:
        if spec["usl"] is not None:
            _hline(fig, spec["usl"], f"USL {spec['usl']:g}", "dot", CRITICAL, 1)
        if spec["lsl"] is not None:
            _hline(fig, spec["lsl"], f"LSL {spec['lsl']:g}", "dot", CRITICAL, 1)

    for change in recipe_changes:
        fig.add_vline(
            x=change["valid_from_utc"],
            line={"width": 1, "dash": "dashdot", "color": ink},
            row="all",
            col=1,
        )
        fig.add_annotation(
            x=change["valid_from_utc"],
            y=1,
            yref="y domain",
            text=f"recipe v{change['recipe_version']} · {float(change['peak_setpoint_c']):g} °C",
            showarrow=False,
            xanchor="left",
            yanchor="top",
            font={"size": 11, "color": ink},
            row=1,
            col=1,
        )

    fig.add_trace(
        go.Scatter(
            x=x,
            y=[p["moving_range"] for p in points],
            mode="lines",
            line={"width": 1.5, "color": color},
            name=f"{line_code} MR",
            showlegend=False,
            customdata=custom,
            hovertemplate="%{customdata[0]}<br>MR %{y:.2f}<extra></extra>",
        ),
        row=2,
        col=1,
    )
    if limits:
        _hline(fig, limits["mr_bar"], f"MR̄ {limits['mr_bar']:.2f}", "solid", ink, 2)
        mr_ucl = 3.267 * limits["mr_bar"]
        _hline(fig, mr_ucl, f"UCL {mr_ucl:.2f}", "dash", ink, 2)

    _base_layout(fig, mode, height=520)
    fig.update_layout(margin={"r": 80})
    return fig


QC_HOVER_FIELDS = ("fails", "inspections", "hour_utc", "boards", "completeness_pct")


def timeline_figure(
    recipes: list[Row],
    usage: list[Row],
    maintenance: list[Row],
    qc_hourly: list[Row],
    fan_hourly: list[Row],
    mode: str,
) -> go.Figure:
    """Lanes per line (recipe version, batch in use, maintenance) above the hourly QC defect rate
    and the hourly oven fan speed, on one simulated-time axis."""
    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        row_heights=[0.44, 0.28, 0.28],
        vertical_spacing=0.07,
        subplot_titles=(
            "What ran on each line",
            "QC defect rate per reflow hour (%)",
            "Oven fan speed per reflow hour (rpm, mean of boards)",
        ),
    )
    _left_titles(fig)
    ends = [u["last_reflow_utc"] for u in usage] + [
        q["hour_utc"] + timedelta(hours=1) for q in qc_hourly
    ]
    data_end = max(ends) if ends else None

    lanes: list[tuple[str, str, datetime, datetime | None, str, str]] = []
    for r in recipes:
        lanes.append(
            (
                r["line_code"],
                "recipe",
                r["valid_from_utc"],
                r["valid_to_utc"],
                f"v{r['recipe_version']} · {float(r['peak_setpoint_c']):g} °C",
                f"{r['recipe_code']} v{r['recipe_version']}",
            )
        )
    for u in usage:
        shared = " (shared)" if u["lines_using_batch"] > 1 else ""
        held = " · QUARANTINED" if u.get("current_status") == "QUARANTINED" else ""
        lanes.append(
            (
                u["line_code"],
                "batch",
                u["first_reflow_utc"],
                u["last_reflow_utc"],
                f"{u['batch_code']}{shared}{held}",
                f"{u['batch_code']} · {u['boards']} boards · now {u.get('current_status')}",
            )
        )
    for m in maintenance:
        end = m["ended_at_utc"] or m["started_at_utc"] + timedelta(minutes=30)
        lanes.append(
            (
                m["line_code"],
                "maintenance",
                m["started_at_utc"],
                end,
                m["event_type"],
                f"{m['maintenance_code']} · {m['description'] or ''}",
            )
        )

    line_codes = sorted({lane[0] for lane in lanes} | {q["line_code"] for q in qc_hourly})
    lane_order = [
        f"{lc} · {kind}" for lc in line_codes for kind in ("recipe", "batch", "maintenance")
    ]
    for lc in line_codes:
        mine = [lane for lane in lanes if lane[0] == lc]
        if not mine:
            continue
        starts = [lane[2] for lane in mine]
        stops = [lane[3] or data_end or lane[2] for lane in mine]
        fig.add_trace(
            go.Bar(
                orientation="h",
                base=starts,
                x=[
                    max((b - a).total_seconds() * 1000, 60_000)
                    for a, b in zip(starts, stops, strict=True)
                ],
                y=[f"{lc} · {lane[1]}" for lane in mine],
                text=[lane[4] for lane in mine],
                # Short bars (maintenance) get their label outside, in ink, never rotated.
                textposition="auto",
                textangle=0,
                insidetextanchor="start",
                insidetextfont={"color": "#ffffff", "size": 11},
                outsidetextfont={"color": INK_SECONDARY[mode], "size": 11},
                cliponaxis=False,
                marker={
                    "color": line_color(lc, mode),
                    "line": {"width": 2, "color": "rgba(0,0,0,0)"},
                },
                customdata=[
                    [lane[5], a, b] for lane, a, b in zip(mine, starts, stops, strict=True)
                ],
                hovertemplate="%{customdata[0]}<br>%{customdata[1]|%m-%d %H:%M} → "
                "%{customdata[2]|%m-%d %H:%M} UTC<extra></extra>",
                name=lc,
                legendgroup=lc,
            ),
            row=1,
            col=1,
        )
        qc = [q for q in qc_hourly if q["line_code"] == lc]
        fig.add_trace(
            go.Scatter(
                x=[q["hour_utc"] + timedelta(minutes=30) for q in qc],
                y=[q["defect_pct"] for q in qc],
                mode="lines+markers",
                line={"width": 2, "color": line_color(lc, mode)},
                marker={"size": 8},
                name=lc,
                legendgroup=lc,
                showlegend=False,
                customdata=[[q[k] for k in QC_HOVER_FIELDS] for q in qc],
                hovertemplate=lc + "<br>%{customdata[2]|%m-%d %H}:00 UTC<br>"
                "%{customdata[0]} of %{customdata[1]} failed (%{y:.1f} %)<br>"
                "QC %{customdata[1]}/%{customdata[3]} boards (completeness "
                "%{customdata[4]:.1f} %)"
                "<extra></extra>",
            ),
            row=2,
            col=1,
        )
        fan = [f for f in fan_hourly if f["line_code"] == lc]
        fig.add_trace(
            go.Scatter(
                x=[f["hour_utc"] + timedelta(minutes=30) for f in fan],
                y=[f["mean_fan_rpm"] for f in fan],
                mode="lines+markers",
                line={"width": 2, "color": line_color(lc, mode)},
                marker={"size": 6},
                name=lc,
                legendgroup=lc,
                showlegend=False,
                customdata=[[f["hour_utc"], f["min_fan_rpm"], f["boards"]] for f in fan],
                hovertemplate=lc + "<br>%{customdata[0]|%m-%d %H}:00 UTC<br>"
                "mean %{y:.0f} rpm, lowest board %{customdata[1]:.0f} rpm<br>"
                "%{customdata[2]} boards<extra></extra>",
            ),
            row=3,
            col=1,
        )

    fig.update_yaxes(categoryorder="array", categoryarray=list(reversed(lane_order)), row=1, col=1)
    fig.update_xaxes(type="date")
    fig.update_yaxes(rangemode="tozero", row=2, col=1)
    _base_layout(fig, mode, height=820)
    fig.update_layout(barmode="overlay", bargap=0.25)
    return fig


def capability_figure(rows: list[Row], metric_label: str, mode: str) -> go.Figure:
    """Cpk per recipe window, one bar group per window, one bar per line."""
    fig = go.Figure()
    windows = sorted({(r["window_seq"], window_label(r)) for r in rows})
    labels = [label for _, label in windows]
    for lc in sorted({r["line_code"] for r in rows}):
        mine = {r["window_seq"]: r for r in rows if r["line_code"] == lc}
        bars = [mine.get(seq) for seq, _ in windows]
        fig.add_trace(
            go.Bar(
                x=labels,
                y=[b["cpk"] if b else None for b in bars],
                name=lc,
                marker={"color": line_color(lc, mode)},
                text=[f"{b['cpk']:.2f}" if b and b["cpk"] is not None else "" for b in bars],
                textposition="outside",
                customdata=[
                    [b["recipe_version"], b["sample_n"], b["cp"]] if b else [None] * 3 for b in bars
                ],
                hovertemplate=lc + "<br>%{x}<br>recipe v%{customdata[0]} · n %{customdata[1]}"
                "<br>Cpk %{y:.3f} · Cp %{customdata[2]:.3f}<extra></extra>",
            )
        )
    ink = INK_SECONDARY[mode]
    fig.add_hline(y=0, line={"width": 1, "color": GRID[mode]})
    for y, text in ((1.33, "1.33 illustrative target"), (1.0, "1.0")):
        fig.add_hline(
            y=y,
            line={"width": 1, "dash": "dash", "color": ink},
            annotation={"text": text, "font": {"size": 11, "color": ink}},
            annotation_position="top left",
        )
    _base_layout(fig, mode, height=420)
    fig.update_layout(
        title={"text": f"Cpk by recipe window · {metric_label}", "font": {"size": 14}},
        barmode="group",
        bargap=0.3,
        bargroupgap=0.05,
        barcornerradius=4,
        yaxis_title="Cpk",
    )
    return fig
