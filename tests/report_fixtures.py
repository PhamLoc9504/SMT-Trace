"""Synthetic incidents and evidence rows shaped like gold.mart_incident(_evidence) for S1, S2 and
S3, for the report tests (no stack). Values are illustrative, not ground truth."""

from datetime import UTC, datetime, timedelta

START = datetime(2026, 1, 6, 6, 0, tzinfo=UTC)
BASELINE = (datetime(2026, 1, 5, 0, 0, tzinfo=UTC), datetime(2026, 1, 5, 8, 0, tzinfo=UTC))


def incident(line: str, hours: float, triggers: str, metrics: str) -> dict:
    return {
        "incident_id": f"INC-{line}-{START:%Y%m%d%H%M}",
        "line_code": line,
        "product_code": "PCB-X72",
        "window_start_utc": START,
        "window_end_utc": START + timedelta(hours=hours),
        "triggers": triggers,
        "signal_metrics": metrics,
        "process_signal_n": 10,
        "quality_bins_n": 2,
        "status": "closed",
    }


def row(inc: dict, line: str, scope: str, category: str, metric: str, **values) -> dict:
    base = {
        "evidence_id": f"{inc['incident_id']}:{category}:{metric}:{line}",
        "incident_id": inc["incident_id"],
        "line_code": line,
        "scope": scope,
        "category": category,
        "metric_name": metric,
        "unit": "min" if category in ("recipe", "material", "maintenance") else "%",
        "baseline_value": None,
        "incident_value": None,
        "delta": None,
        "baseline_text": None,
        "incident_text": None,
        "baseline_n": None,
        "incident_n": None,
        "baseline_start_utc": BASELINE[0],
        "baseline_end_utc": BASELINE[1],
        "window_start_utc": inc["window_start_utc"],
        "window_end_utc": inc["window_end_utc"],
        "completeness_pct": 100.0,
    }
    if "baseline_value" in values and "incident_value" in values:
        base["delta"] = round(values["incident_value"] - values["baseline_value"], 2)
    base.update(values)
    return base


def metrics(
    inc: dict,
    line: str,
    scope: str,
    defect=(1.25, 1.25),
    fan=(2400.0, 2400.0),
    peak=(245.4, 245.4),
    void=(8.0, 8.0),
) -> list[dict]:
    def m(category, metric, unit, pair, n=240):
        return row(
            inc,
            line,
            scope,
            category,
            metric,
            unit=unit,
            baseline_value=pair[0],
            incident_value=pair[1],
            baseline_n=240,
            incident_n=n,
        )

    return [
        m("quality", "defect_rate_pct", "%", defect),
        m("quality", "mean_void_pct", "%", void),
        m("equipment", "mean_fan_rpm", "rpm", fan),
        m("process", "peak_temp_c", "C", peak),
    ]


def s1() -> tuple[dict, list[dict]]:
    """SMT-03 recipe setpoint 245 -> 252 at the onset; a new batch on both lines 15 min before."""
    inc = incident("SMT-03", 8, "both", "defect_rate,peak_temp_c")
    ev = metrics(inc, "SMT-03", "affected", defect=(0.0, 6.28), peak=(245.45, 252.48))
    ev += metrics(inc, "SMT-02", "control")
    ev += [
        row(
            inc,
            "SMT-03",
            "affected",
            "recipe",
            "v2",
            incident_value=0.0,
            baseline_text="v1 · 245 °C",
            incident_text="v2 · 252 °C",
        ),
        row(
            inc,
            "SMT-03",
            "affected",
            "material",
            "SP-0005",
            incident_value=-15.0,
            baseline_text="SP-0004",
            incident_text="CONSUMED",
        ),
        row(
            inc,
            "SMT-02",
            "control",
            "material",
            "SP-0005",
            incident_value=-14.0,
            baseline_text="SP-0003",
            incident_text="CONSUMED",
        ),
    ]
    return inc, ev


def s2() -> tuple[dict, list[dict]]:
    """A quarantined batch on both lines at the onset; maintenance on one line 3 h later."""
    inc = incident("SMT-02", 8, "quality", "defect_rate")
    ev = metrics(inc, "SMT-02", "affected", defect=(1.25, 9.58), void=(7.95, 15.03))
    ev += metrics(inc, "SMT-03", "affected", defect=(0.0, 5.83), void=(8.07, 15.07))
    ev += [
        row(
            inc,
            "SMT-02",
            "affected",
            "material",
            "SP-0008",
            incident_value=0.0,
            baseline_text="SP-0006",
            incident_text="QUARANTINED",
        ),
        row(
            inc,
            "SMT-03",
            "affected",
            "material",
            "SP-0008",
            incident_value=1.0,
            baseline_text="SP-0007",
            incident_text="QUARANTINED",
        ),
        row(
            inc,
            "SMT-02",
            "affected",
            "maintenance",
            "MNT-SMT02-0003",
            incident_value=180.0,
            incident_text="PREVENTIVE · Reflow zone blower and fan guard inspection",
        ),
    ]
    return inc, ev


def s3() -> tuple[dict, list[dict]]:
    """SMT-02 fan 12 % down, repaired at the window end; a batch rollover 212 min in."""
    inc = incident("SMT-02", 25.5, "both", "defect_rate,peak_temp_c")
    ev = metrics(
        inc, "SMT-02", "affected", defect=(1.25, 3.39), fan=(2399.94, 2111.7), peak=(245.36, 240.61)
    )
    ev += metrics(inc, "SMT-03", "control", fan=(2400.0, 2399.99))
    ev += [
        row(
            inc,
            "SMT-02",
            "affected",
            "material",
            "SP-0012",
            incident_value=212.0,
            baseline_text="SP-0010",
            incident_text="CONSUMED",
        ),
        row(
            inc,
            "SMT-02",
            "affected",
            "maintenance",
            "MNT-SMT02-0006",
            incident_value=932.0,
            incident_text="INSPECTION · Blower speed low alarm; alarm reset",
        ),
        row(
            inc,
            "SMT-02",
            "affected",
            "maintenance",
            "MNT-SMT02-0007",
            incident_value=1530.0,
            incident_text="CORRECTIVE · Reflow zone 6-7 blower motor replaced",
        ),
    ]
    return inc, ev


PASSING_RUN = {"status": "pass"}
