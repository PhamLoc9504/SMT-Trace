"""LLM mode with a fake urlopen: success, parse errors, network errors and ungrounded output all
behave, and the request carries only Gold rows. No network."""

import io
import json
import urllib.error

from report_fixtures import PASSING_RUN, s1

from smt_trace.common.config import LLMSettings, llm_settings
from smt_trace.report.llm import SYSTEM_PROMPT, llm_report, parse_claims
from smt_trace.report.template import build_report

SETTINGS = LLMSettings(base_url="http://llm.test/v1", model="test-model", api_key="k")
INCIDENT, EVIDENCE = s1()
PEAK = "INC-SMT-03-202601060600:process:peak_temp_c:SMT-03"


class FakeUrlopen:
    """Records the request and answers with a chat completion holding `content`."""

    def __init__(self, content: str | None = None, error: Exception | None = None):
        self.content, self.error, self.requests = content, error, []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        body = {"choices": [{"message": {"content": self.content}}]}
        return io.BytesIO(json.dumps(body).encode())


def answer(*claims: dict) -> str:
    return json.dumps({"claims": list(claims)})


def test_grounded_llm_output_is_used():
    fake = FakeUrlopen(
        "```json\n"
        + answer({"section": "summary", "text": "Peak 245.45 → 252.48 C.", "evidence_ids": [PEAK]})
        + "\n```"
    )

    report = llm_report(INCIDENT, EVIDENCE, PASSING_RUN, SETTINGS, fake)

    assert report.source == "llm"
    assert report.claims[0].evidence_ids == (PEAK,)
    request, timeout = fake.requests[0]
    assert request.full_url == "http://llm.test/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer k"
    assert timeout == 60
    sent = json.loads(request.data)
    assert sent["model"] == "test-model"
    assert sent["messages"][0]["content"] == SYSTEM_PROMPT
    user = json.loads(sent["messages"][1]["content"])
    assert {r["evidence_id"] for r in user["evidence"]} == {r["evidence_id"] for r in EVIDENCE}
    assert user["incident"]["window_start_utc"] == "2026-01-06 06:00"


def test_ungrounded_llm_output_falls_back_to_the_template():
    fake = FakeUrlopen(
        answer({"section": "summary", "text": "Peak rose by 9 C.", "evidence_ids": [PEAK]})
    )

    report = llm_report(INCIDENT, EVIDENCE, PASSING_RUN, SETTINGS, fake)

    assert report.source == "template"
    assert report.claims == build_report(INCIDENT, EVIDENCE, PASSING_RUN)
    assert "not grounded" in report.note and "'9'" in report.note


def test_parse_error_falls_back():
    report = llm_report(INCIDENT, EVIDENCE, PASSING_RUN, SETTINGS, FakeUrlopen("I think..."))

    assert report.source == "template"
    assert "ValueError" in report.note


def test_network_error_falls_back():
    fake = FakeUrlopen(error=urllib.error.URLError("connection refused"))

    report = llm_report(INCIDENT, EVIDENCE, PASSING_RUN, SETTINGS, fake)

    assert report.source == "template"
    assert "URLError" in report.note


def test_not_configured_uses_the_template(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)

    report = llm_report(INCIDENT, EVIDENCE, PASSING_RUN)

    assert report.source == "template"
    assert "not configured" in report.note


def test_llm_settings_need_url_and_model(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1/")
    monkeypatch.setenv("LLM_MODEL", "")
    assert llm_settings() is None

    monkeypatch.setenv("LLM_MODEL", "qwen")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert llm_settings() == LLMSettings("http://localhost:11434/v1", "qwen", None)


def test_parse_claims_rejects_malformed_items():
    for content in ('{"claims": []}', '{"claims": [{"section": 1}]}', '{"x": 1}'):
        try:
            parse_claims(content)
        except ValueError:
            continue
        raise AssertionError(f"accepted {content}")
