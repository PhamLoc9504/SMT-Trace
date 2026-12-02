"""Grounding check for report claims (spc-and-evidence.md). It checks grounding, not reasoning:

1. Every claim names a known section and cites at least one evidence id, and every id exists. A
   `data_gaps` claim may cite none (it reports missing evidence), but then it may hold no number.
2. Every number in the text equals a numeric field of a cited row (NUMERIC_FIELDS, sign ignored)
   rounded to the decimals written (at most 2, the precision of the mart), or a number in a cited
   row's text (for example the setpoint in `v2 · 252 °C`).
3. A `YYYY-MM-DD HH:MM` time equals one of the cited rows' window or baseline times.

Digits that belong to codes are not numbers: SMT-03, SP-0008, v2, INC-SMT-03-202601060600,
MNT-SMT02-0003, zones 6-7.
"""

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from smt_trace.report.template import SECTIONS, Claim

NUMERIC_FIELDS = (
    "baseline_value",
    "incident_value",
    "delta",
    "baseline_n",
    "incident_n",
    "completeness_pct",
)
TEXT_FIELDS = ("baseline_text", "incident_text")
TIME_FIELDS = ("baseline_start_utc", "baseline_end_utc", "window_start_utc", "window_end_utc")
MAX_DECIMALS = 2
TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}\b")
# A number not glued to a word, a code or a time: letters, digits, '_', '-', '.', ':' or '/'
# before it, or after it (a '.' after it may end a sentence).
NUMBER = re.compile(r"(?<![\w.\-/:])-?\d+(?:\.\d+)?(?![\w\-/:]|\.\d)")


def numbers(text: str) -> list[str]:
    return NUMBER.findall(TIME.sub(" ", text))


def _time_text(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.strftime("%Y-%m-%d %H:%M")


def _matches(token: str, value: float | int) -> bool:
    written = abs(Decimal(token))
    places = -written.as_tuple().exponent if "." in token else 0
    if places > MAX_DECIMALS:
        return False
    rounded = abs(Decimal(str(value))).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    return rounded == written


def validate(claims: list[Claim], evidence: list[dict]) -> list[str]:
    """Problems found, empty when every claim is grounded in the evidence rows."""
    by_id = {r["evidence_id"]: r for r in evidence}
    problems = []
    for n, claim in enumerate(claims, start=1):
        where = f"claim {n} ({claim.section})"
        if claim.section not in SECTIONS:
            problems.append(f"{where}: unknown section")
        if not claim.evidence_ids and claim.section != "data_gaps":
            problems.append(f"{where}: cites no evidence id")
        unknown = [i for i in claim.evidence_ids if i not in by_id]
        if unknown:
            problems.append(f"{where}: unknown evidence id(s) {', '.join(unknown)}")
        cited = [by_id[i] for i in claim.evidence_ids if i in by_id]

        values = [r[f] for r in cited for f in NUMERIC_FIELDS if r.get(f) is not None]
        text_numbers = {
            abs(Decimal(t)) for r in cited for f in TEXT_FIELDS for t in numbers(r.get(f) or "")
        }
        for token in numbers(claim.text):
            if abs(Decimal(token)) in text_numbers or any(_matches(token, v) for v in values):
                continue
            problems.append(f"{where}: {token!r} does not match a cited row")

        times = {_time_text(r.get(f)) for r in cited for f in TIME_FIELDS}
        for token in TIME.findall(claim.text):
            if _time_text(token) not in times:
                problems.append(f"{where}: time {token!r} is not a cited window")
    return problems
