"""Deterministic, offline incident report built only from the incident's Gold evidence rows
(gold.mart_incident_evidence) and the latest dbt run status.

Every number in a claim is formatted from a field of a row the claim cites, so the report passes
`validator.validate`. Ranking (spc-and-evidence.md):

- candidates: a recipe setpoint change, a paste batch or a maintenance entry starting on an
  affected line at most ONSET_SLACK_MIN after the incident start (the mart already limits how far
  before), and an oven fan at least FAN_DROP below its baseline on the incident line;
- for: shared by every affected line; batch QUARANTINED; the control line's fan unchanged; a
  CORRECTIVE repair at the window end;
- against (ruled out): a control line had the same factor without an incident of its own; the
  factor is on only some affected lines. A factor that starts later than ONSET_SLACK_MIN after
  the onset is ruled out too: it cannot have started the incident.

Hypotheses rank by (for - against), ties by CATEGORY_ORDER.
"""

from dataclasses import dataclass, field

SECTIONS = ("summary", "hypotheses", "evidence", "ruled_out", "data_gaps", "next_checks")
FACTOR_CATEGORIES = ("recipe", "material", "maintenance")
CATEGORY_ORDER = ("recipe", "material", "equipment", "maintenance")
ONSET_SLACK_MIN = 30  # a factor may start this long after the onset and still be a candidate
FAN_DROP = 0.05  # equipment candidate: fan at least 5 % below its baseline
QUALITY_METRICS = ("defect_rate_pct", "mean_void_pct", "top_defect_code")

NEXT_CHECKS = {
    "recipe": (
        "Review the recipe change record and its approval, then profile the oven with a "
        "thermocouple board on the previous and the new setpoint before releasing the line."
    ),
    "material": (
        "Hold the remaining stock of the batch, request the supplier certificate of analysis and "
        "run a void and solder ball test on a retained sample against a fresh batch."
    ),
    "equipment": (
        "Check blower motor current, bearing condition and fan speed alarm limits, and re-profile "
        "the oven after any repair."
    ),
    "maintenance": (
        "Review the maintenance work order and verify the oven profile after the intervention."
    ),
}
NO_CANDIDATE_CHECK = (
    "No recorded factor explains the incident: widen the lookback window and check causes that "
    "Gold does not record (operator notes, ambient conditions)."
)


@dataclass(frozen=True)
class Claim:
    section: str
    text: str
    evidence_ids: tuple[str, ...] = ()


@dataclass
class Candidate:
    category: str
    label: str
    rows: list[dict]
    reasons_for: list[str] = field(default_factory=list)
    reasons_against: list[str] = field(default_factory=list)

    @property
    def score(self) -> int:
        return len(self.reasons_for) - len(self.reasons_against)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r["evidence_id"] for r in self.rows))


def num(value: float | int | None, decimals: int = 2) -> str:
    if value is None:
        return "no data"
    return f"{value:.{decimals}f}"


def minutes(value: float) -> str:
    """Minutes from the onset, signed: '-15', '+212', '0'."""
    return f"{value:+.0f}" if round(value) else "0"


def _setpoint(text: str | None) -> str | None:
    """'v2 · 252 °C' -> '252 °C'."""
    if not text or " · " not in text:
        return None
    return text.split(" · ", 1)[1]


def _factor_key(row: dict) -> tuple[str, str]:
    """What makes two lines' factor rows 'the same factor': the batch code, the new setpoint, or
    the maintenance type and description."""
    if row["category"] == "material":
        return ("material", row["metric_name"])
    return (row["category"], row["incident_text"] or row["metric_name"])


def _factor_label(category: str, rows: list[dict]) -> str:
    starts = ", ".join(f"{r['line_code']} {minutes(r['incident_value'])} min" for r in rows)
    first = rows[0]
    if category == "recipe":
        return (
            f"recipe change {first['baseline_text']} → {first['incident_text']} "
            f"({starts} from the onset)"
        )
    if category == "material":
        status = first["incident_text"] or "unknown"
        return (
            f"paste batch {first['metric_name']}, current status {status} ({starts} from the onset)"
        )
    return f"maintenance {first['metric_name']} ({first['incident_text']}; {starts} from the onset)"


def _factor_candidates(
    evidence: list[dict], affected: list[str]
) -> tuple[list[Candidate], list[dict]]:
    """Factor candidates, and the factor rows of affected lines that start after the onset."""
    groups: dict[tuple[str, str], list[dict]] = {}
    late = []
    for r in evidence:
        if r["category"] not in FACTOR_CATEGORIES or r["incident_value"] is None:
            continue
        if r["incident_value"] > ONSET_SLACK_MIN:
            if r["scope"] == "affected":
                late.append(r)
            continue
        if r["category"] == "recipe" and (
            _setpoint(r["baseline_text"]) is None
            or _setpoint(r["baseline_text"]) == _setpoint(r["incident_text"])
        ):
            continue  # a new version without a setpoint change
        groups.setdefault(_factor_key(r), []).append(r)

    candidates = []
    for (category, _), rows in groups.items():
        rows.sort(key=lambda r: (r["scope"] != "affected", r["line_code"]))
        on_affected = sorted({r["line_code"] for r in rows if r["scope"] == "affected"})
        on_control = sorted({r["line_code"] for r in rows if r["scope"] == "control"})
        if not on_affected:
            continue
        c = Candidate(category, _factor_label(category, rows), rows)
        if on_affected == affected:
            c.reasons_for.append(f"present on every affected line ({', '.join(affected)})")
        else:
            c.reasons_against.append(
                f"only on {', '.join(on_affected)} of the affected lines {', '.join(affected)}"
            )
        if category == "material" and any(r["incident_text"] == "QUARANTINED" for r in rows):
            c.reasons_for.append("the batch is QUARANTINED")
        if on_control:
            c.reasons_against.append(
                f"control line {', '.join(on_control)} had the same {category} without an "
                "incident of its own"
            )
        candidates.append(c)
    late.sort(key=lambda r: (r["incident_value"], r["line_code"], r["metric_name"]))
    return candidates, late


def _fan_down(row: dict | None) -> bool:
    return bool(
        row
        and row["baseline_value"]
        and row["incident_value"] is not None
        and row["incident_value"] <= (1 - FAN_DROP) * row["baseline_value"]
    )


def _equipment_candidate(
    incident: dict, evidence: list[dict], affected: list[str], control: list[str]
) -> Candidate | None:
    fan = {r["line_code"]: r for r in evidence if r["metric_name"] == "mean_fan_rpm"}
    line = incident["line_code"]
    if not _fan_down(fan.get(line)):
        return None
    rows = [fan[x] for x in dict.fromkeys([line, *affected, *control]) if x in fan]
    own = fan[line]
    c = Candidate(
        "equipment",
        f"oven fan speed on {line} {num(own['baseline_value'])} → {num(own['incident_value'])} "
        f"rpm (delta {num(own['delta'])})",
        rows,
    )
    down = [x for x in affected if _fan_down(fan.get(x))]
    if down == affected:
        c.reasons_for.append(f"fan speed down on every affected line ({', '.join(affected)})")
    else:
        c.reasons_against.append(f"fan speed down only on {', '.join(down)}")
    control_down = [x for x in control if _fan_down(fan.get(x))]
    if control and not control_down:
        c.reasons_for.append(f"control line {', '.join(control)} fan unchanged")
    if control_down:
        c.reasons_against.append(f"control line {', '.join(control_down)} fan also down")
    window_min = (incident["window_end_utc"] - incident["window_start_utc"]).total_seconds() / 60
    repairs = [
        r
        for r in evidence
        if r["category"] == "maintenance"
        and r["scope"] == "affected"
        and (r["incident_text"] or "").startswith("CORRECTIVE")
        and r["incident_value"] is not None
        and abs(r["incident_value"] - window_min) <= ONSET_SLACK_MIN
    ]
    for r in repairs:
        c.rows.append(r)
        c.reasons_for.append(
            f"CORRECTIVE repair {r['metric_name']} on {r['line_code']} at "
            f"{minutes(r['incident_value'])} min, at the window end, after which the signals stop"
        )
    return c


def _top_code(row: dict, period: str) -> str:
    code = row[f"{period}_text"]
    return f"{code} {num(row[f'{period}_value'])} %" if code else "none"


def _metric_claim(metric: str, unit: str, rows: list[dict]) -> Claim:
    parts = []
    for r in rows:
        if metric == "top_defect_code":
            parts.append(
                f"{r['line_code']} ({r['scope']}) {_top_code(r, 'baseline')} → "
                f"{_top_code(r, 'incident')} of {r['incident_n']} fails"
            )
        else:
            parts.append(
                f"{r['line_code']} ({r['scope']}) {num(r['baseline_value'])} → "
                f"{num(r['incident_value'])} {unit}, delta {num(r['delta'])}, "
                f"n {r['incident_n']}"
            )
    return Claim(
        "evidence", f"{metric}: " + "; ".join(parts) + ".", tuple(r["evidence_id"] for r in rows)
    )


def build_report(incident: dict, evidence: list[dict], dbt_status: dict | None) -> list[Claim]:
    """Claims in SECTIONS order for one incident (a mart_incident row), from its evidence rows
    and the latest dbt run (a mart_dbt_test_run row, or None)."""
    line = incident["line_code"]
    affected = sorted({r["line_code"] for r in evidence if r["scope"] == "affected"})
    control = sorted({r["line_code"] for r in evidence if r["scope"] == "control"})
    by_key = {(r["metric_name"], r["line_code"]): r for r in evidence}

    lines = list(dict.fromkeys([line, *affected, *control]))

    def ordered(metric: str) -> list[dict]:
        """The metric's rows, incident line first, then affected, then control lines."""
        return [by_key[(metric, x)] for x in lines if (metric, x) in by_key]

    candidates, late = _factor_candidates(evidence, affected)
    equipment = _equipment_candidate(incident, evidence, affected, control)
    if equipment:
        candidates.append(equipment)
    hypotheses = sorted(
        (c for c in candidates if not c.reasons_against),
        key=lambda c: (-c.score, CATEGORY_ORDER.index(c.category), c.label),
    )
    ruled_out = [c for c in candidates if c.reasons_against]

    claims = []
    defect = by_key.get(("defect_rate_pct", line))
    summary = (
        f"{incident['incident_id']} on {line} ({incident['status']}): {incident['triggers']} "
        f"trigger, signals in {incident['signal_metrics'].replace(',', ', ')}."
    )
    summary_ids = []
    if defect:
        summary += (
            f" Defect rate {num(defect['baseline_value'])} → {num(defect['incident_value'])} % "
            f"(n {defect['incident_n']})."
        )
        summary_ids.append(defect["evidence_id"])
    if hypotheses:
        top = hypotheses[0]
        summary += f" Leading hypothesis: {top.category}, {top.label}."
        summary_ids.extend(top.ids)
    else:
        summary += " No recorded factor qualifies as a hypothesis."
    claims.append(Claim("summary", summary, tuple(dict.fromkeys(summary_ids))))

    for rank, c in enumerate(hypotheses):
        lead = "Leading hypothesis" if rank == 0 else "Alternative"
        claims.append(
            Claim(
                "hypotheses",
                f"{lead} ({c.category}): {c.label}. For: {'; '.join(c.reasons_for) or 'none'}.",
                c.ids,
            )
        )

    metrics = ["defect_rate_pct", "mean_void_pct", "top_defect_code", "mean_fan_rpm"]
    metrics += [m for m in incident["signal_metrics"].split(",") if (m, line) in by_key]
    for metric in metrics:
        rows = ordered(metric)
        if rows:
            claims.append(_metric_claim(metric, rows[0]["unit"] or "", rows))

    for c in ruled_out:
        claims.append(
            Claim(
                "ruled_out",
                f"{c.category}: {c.label}. Against: {'; '.join(c.reasons_against)}.",
                c.ids,
            )
        )
    for r in late:
        what = r["incident_text"] or ""
        claims.append(
            Claim(
                "ruled_out",
                f"{r['category']} {r['metric_name']} on {r['line_code']} ({what}) started "
                f"{minutes(r['incident_value'])} min from the onset, after the incident began, "
                "so it cannot have started it.",
                (r["evidence_id"],),
            )
        )

    gaps = [d for d in ordered("defect_rate_pct") if (d["completeness_pct"] or 0) < 100]
    for d in gaps:
        claims.append(
            Claim(
                "data_gaps",
                f"QC completeness on {d['line_code']} is {num(d['completeness_pct'])} % in the "
                "window: late QC records may still change the quality evidence.",
                (d["evidence_id"],),
            )
        )
    if not gaps and ordered("defect_rate_pct"):
        rows = ordered("defect_rate_pct")
        claims.append(
            Claim(
                "data_gaps",
                f"QC completeness is {num(rows[0]['completeness_pct'])} % on every line in the "
                "window.",
                tuple(r["evidence_id"] for r in rows),
            )
        )
    if dbt_status is None:
        claims.append(
            Claim("data_gaps", "No dbt test run is recorded: the evidence is not validated.")
        )
    elif dbt_status["status"] != "pass":
        claims.append(
            Claim(
                "data_gaps",
                f"The latest dbt run status is {dbt_status['status']}: some evidence may fail "
                "its tests.",
            )
        )

    if hypotheses:
        top = hypotheses[0]
        claims.append(Claim("next_checks", NEXT_CHECKS[top.category], top.ids[:1]))
    elif defect:
        claims.append(Claim("next_checks", NO_CANDIDATE_CHECK, (defect["evidence_id"],)))
    return claims


def top_category(claims: list[Claim]) -> str | None:
    """Category of the leading hypothesis (the category part of its first evidence id)."""
    first = next((c for c in claims if c.section == "hypotheses"), None)
    return first.evidence_ids[0].split(":")[1] if first and first.evidence_ids else None


def ruled_out_categories(claims: list[Claim]) -> set[str]:
    return {i.split(":")[1] for c in claims if c.section == "ruled_out" for i in c.evidence_ids}
