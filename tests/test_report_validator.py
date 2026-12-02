"""Grounding validator: ids, numbers at the written precision, code tokens and times."""

from report_fixtures import s1

from smt_trace.report.template import Claim
from smt_trace.report.validator import numbers, validate

INCIDENT, EVIDENCE = s1()
PEAK = "INC-SMT-03-202601060600:process:peak_temp_c:SMT-03"
RECIPE = "INC-SMT-03-202601060600:recipe:v2:SMT-03"


def check(text: str, *ids: str, section: str = "evidence") -> list[str]:
    return validate([Claim(section, text, ids)], EVIDENCE)


def test_grounded_claims_pass():
    assert check("Peak 245.45 → 252.48 C, delta 7.03, n 240.", PEAK) == []
    assert check("Peak rose to 252.5 C (252 rounded).", PEAK) == []
    assert check("Recipe v1 · 245 °C → v2 · 252 °C, 0 min from the onset.", RECIPE) == []


def test_negative_values_and_signs_compare_by_magnitude():
    batch = "INC-SMT-03-202601060600:material:SP-0005:SMT-03"
    assert check("SP-0005 started -15 min from the onset.", batch) == []
    assert check("SP-0005 started 15 min before the onset.", batch) == []


def test_unknown_id_fails():
    problems = check("Peak 252.48 C.", "INC-X:process:peak_temp_c:SMT-03")

    assert len(problems) == 2
    assert "unknown evidence id" in problems[0]


def test_missing_citation_fails_except_a_numberless_data_gap():
    assert "cites no evidence id" in check("Peak rose sharply.")[0]
    assert check("No dbt test run is recorded.", section="data_gaps") == []
    assert check("Only 93 % of boards are inspected.", section="data_gaps") != []


def test_uncited_number_fails():
    problems = check("Peak 252.48 C, 3 times the usual spread.", PEAK)

    assert problems == ["claim 1 (evidence): '3' does not match a cited row"]


def test_number_from_an_uncited_row_fails():
    # 6.28 is the SMT-03 defect rate, but only the peak row is cited.
    assert check("Defect rate 6.28 %.", PEAK) != []


def test_wrong_precision_fails():
    assert check("Peak 252.4 C.", PEAK) != []  # 252.48 rounds to 252.5
    assert check("Peak 252.49 C.", PEAK) != []
    assert check("Peak 252.480 C.", PEAK) != []  # more decimals than the mart holds


def test_code_tokens_are_not_numbers():
    text = "INC-SMT-03-202601060600 on SMT-03, batch SP-0005, v2, MNT-SMT02-0003, zones 6-7."

    assert numbers(text) == []
    assert check(text, PEAK) == []


def test_times_must_be_a_cited_window():
    assert check("Window from 2026-01-06 06:00 to 2026-01-06 14:00.", PEAK) == []
    assert "time '2026-01-06 07:00'" in check("It began at 2026-01-06 07:00.", PEAK)[0]


def test_unknown_section_fails():
    assert "unknown section" in check("Peak 252.48 C.", PEAK, section="verdict")[0]
