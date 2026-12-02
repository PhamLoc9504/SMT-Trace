"""Template report on S1/S2/S3-shaped evidence: ranking, ruled-out factors and grounding."""

import pytest
from report_fixtures import PASSING_RUN, s1, s2, s3

from smt_trace.report.template import (
    SECTIONS,
    build_report,
    ruled_out_categories,
    top_category,
)
from smt_trace.report.validator import validate


@pytest.mark.parametrize(
    ("scenario", "cause", "distractor"),
    [(s1, "recipe", "material"), (s2, "material", "maintenance"), (s3, "equipment", "material")],
)
def test_ranks_the_cause_first_and_rules_out_the_distractor(scenario, cause, distractor):
    incident, evidence = scenario()

    claims = build_report(incident, evidence, PASSING_RUN)

    assert top_category(claims) == cause
    assert distractor in ruled_out_categories(claims)
    assert validate(claims, evidence) == []


def test_sections_come_in_order_and_each_is_present():
    claims = build_report(*s1(), PASSING_RUN)

    order = [SECTIONS.index(c.section) for c in claims]
    assert order == sorted(order)
    assert {c.section for c in claims} == set(SECTIONS)


def test_s1_shared_batch_is_ruled_out_by_the_control_line():
    claims = build_report(*s1(), PASSING_RUN)

    ruled = [c for c in claims if c.section == "ruled_out"]
    assert len(ruled) == 1
    assert "control line SMT-02 had the same material" in ruled[0].text
    assert ruled[0].evidence_ids == (
        "INC-SMT-03-202601060600:material:SP-0005:SMT-03",
        "INC-SMT-03-202601060600:material:SP-0005:SMT-02",
    )


def test_s2_maintenance_after_the_onset_is_ruled_out():
    claims = build_report(*s2(), PASSING_RUN)

    hypothesis = next(c for c in claims if c.section == "hypotheses")
    assert "the batch is QUARANTINED" in hypothesis.text
    assert "present on every affected line (SMT-02, SMT-03)" in hypothesis.text
    late = next(c for c in claims if "MNT-SMT02-0003" in c.text and c.section == "ruled_out")
    assert "+180 min from the onset" in late.text


def test_s3_repair_at_the_window_end_supports_the_equipment_hypothesis():
    claims = build_report(*s3(), PASSING_RUN)

    hypothesis = next(c for c in claims if c.section == "hypotheses")
    assert "control line SMT-03 fan unchanged" in hypothesis.text
    assert "CORRECTIVE repair MNT-SMT02-0007" in hypothesis.text
    assert "INC-SMT-02-202601060600:maintenance:MNT-SMT02-0007:SMT-02" in hypothesis.evidence_ids
    # The rollover 212 min into the window is not a candidate.
    assert not any("SP-0012" in c.text for c in claims if c.section == "hypotheses")


def test_data_gaps_report_incomplete_qc_and_a_failed_dbt_run():
    incident, evidence = s1()
    for r in evidence:
        if r["line_code"] == "SMT-03":
            r["completeness_pct"] = 93.75

    claims = build_report(incident, evidence, {"status": "fail"})

    gaps = [c for c in claims if c.section == "data_gaps"]
    assert any("93.75 %" in c.text and "SMT-03" in c.text for c in gaps)
    assert any(c.evidence_ids == () and "status is fail" in c.text for c in gaps)
    assert validate(claims, evidence) == []


def test_no_dbt_run_recorded_is_a_data_gap():
    claims = build_report(*s2(), None)

    assert any(c.section == "data_gaps" and "No dbt test run" in c.text for c in claims)


def test_no_candidate_gives_no_hypothesis_but_a_grounded_report():
    incident, evidence = s1()
    evidence = [r for r in evidence if r["category"] not in ("recipe", "material")]

    claims = build_report(incident, evidence, PASSING_RUN)

    assert top_category(claims) is None
    assert "No recorded factor" in claims[0].text
    assert validate(claims, evidence) == []


def test_report_is_deterministic():
    assert build_report(*s3(), PASSING_RUN) == build_report(*s3(), PASSING_RUN)
