"""Optional LLM report through any OpenAI-compatible chat completions endpoint (stdlib urllib, no
SDK). Only the incident's Gold rows are sent (codes, never UUIDs). The answer is kept only when it
parses and passes `validator.validate`; otherwise the template report is shown with the reason."""

import json
import logging
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from smt_trace.common.config import LLMSettings, llm_settings
from smt_trace.report.template import SECTIONS, Claim, build_report
from smt_trace.report.validator import validate

logger = logging.getLogger(__name__)

TIMEOUT_S = 60
SYSTEM_PROMPT = f"""You write an investigation report for a deviation on an SMT reflow line.
The user message is JSON with the incident, its evidence rows and the latest dbt test status.
Use only that data.

Answer with one JSON object and nothing else:
{{"claims": [{{"section": "...", "text": "...", "evidence_ids": ["..."]}}]}}

Rules:
- section is one of: {", ".join(SECTIONS)}. Order hypotheses from strongest to weakest.
- Every claim cites at least one evidence_id from the input. Only a data_gaps claim about missing
  data may cite none, and then it contains no number.
- Every number you write is copied from a cited row: baseline_value, incident_value, delta,
  baseline_n, incident_n or completeness_pct (same or fewer decimals, at most 2), or a number in
  its baseline_text or incident_text. Do not compute new numbers (no ratios, sums, durations).
- Factor rows (recipe, material, maintenance) give in incident_value the minutes from the onset;
  a factor that starts more than 30 minutes after the onset cannot have started the incident.
- A control line had no incident of its own; a factor it shares is unlikely to be the cause.
- Write codes exactly as given (SMT-03, SP-0008, v2). Causes are hypotheses, not verdicts.
"""


@dataclass(frozen=True)
class Report:
    claims: list[Claim]
    source: str  # "llm" or "template"
    note: str = ""  # why the template is shown instead of the LLM output


def _json_safe(row: dict) -> dict:
    return {
        k: v.strftime("%Y-%m-%d %H:%M") if isinstance(v, datetime) else v
        for k, v in row.items()
        if not k.startswith("_")
    }


def payload(incident: dict, evidence: list[dict], dbt_status: dict | None) -> dict:
    return {
        "incident": _json_safe(incident),
        "evidence": [_json_safe(r) for r in evidence],
        "latest_dbt_run_status": dbt_status["status"] if dbt_status else "none recorded",
    }


def parse_claims(content: str) -> list[Claim]:
    """Claims from the model's message, tolerating a ```json fence around the object."""
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the answer")
    raw = json.loads(content[start : end + 1]).get("claims")
    if not isinstance(raw, list) or not raw:
        raise ValueError("'claims' is missing or empty")
    claims = []
    for item in raw:
        ids = item.get("evidence_ids") or []
        if not isinstance(item.get("section"), str) or not isinstance(item.get("text"), str):
            raise ValueError(f"malformed claim: {item!r}"[:200])
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError(f"malformed evidence_ids: {ids!r}"[:200])
        claims.append(Claim(item["section"], item["text"], tuple(ids)))
    return claims


def ask(settings: LLMSettings, body: dict, urlopen: Callable = urllib.request.urlopen) -> str:
    headers = {"Content-Type": "application/json"}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    request = urllib.request.Request(
        f"{settings.base_url}/chat/completions",
        data=json.dumps(
            {
                "model": settings.model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(body, ensure_ascii=False)},
                ],
            }
        ).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urlopen(request, timeout=TIMEOUT_S) as response:
        answer = json.loads(response.read().decode("utf-8"))
    return answer["choices"][0]["message"]["content"]


def llm_report(
    incident: dict,
    evidence: list[dict],
    dbt_status: dict | None,
    settings: LLMSettings | None = None,
    urlopen: Callable = urllib.request.urlopen,
) -> Report:
    """The LLM's claims when they parse and validate, else the template report and the reason."""
    template = build_report(incident, evidence, dbt_status)
    settings = settings or llm_settings()
    if settings is None:
        return Report(template, "template", "LLM not configured (set LLM_BASE_URL and LLM_MODEL)")
    try:
        content = ask(settings, payload(incident, evidence, dbt_status), urlopen)
        claims = parse_claims(content)
    except Exception as exc:  # network, HTTP, timeout or parse error: never break the page
        logger.warning("LLM report failed: %s", exc)
        return Report(template, "template", f"LLM output discarded: {type(exc).__name__}: {exc}")
    problems = validate(claims, evidence)
    if problems:
        shown = "; ".join(problems[:5]) + (f" (+{len(problems) - 5} more)" * (len(problems) > 5))
        return Report(template, "template", f"LLM output discarded, not grounded: {shown}")
    return Report(claims, "llm")
