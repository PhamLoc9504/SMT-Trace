"""S1 signature in the generated data, checked against ground truth (tests only)."""

import statistics
from pathlib import Path

import pytest
import yaml

GROUND_TRUTH = yaml.safe_load(
    (Path(__file__).parents[1] / "scenarios" / "ground_truth.yaml").read_text(encoding="utf-8")
)
S1 = next(s for s in GROUND_TRUTH["scenarios"] if s["id"] == "S1")
BASELINE = GROUND_TRUTH["baseline"]
AFFECTED = S1["affected_lines"][0]
CONTROL = S1["control_lines"][0]


@pytest.fixture(params=["smoke", "full"])
def case(request, smoke_summary, full_s1_summary):
    summary = smoke_summary if request.param == "smoke" else full_s1_summary
    return summary, S1["windows"][request.param]


def boards(summary, line, start_h, end_h):
    return [b for b in summary.boards.values() if b.line_code == line and start_h <= b.hour < end_h]


def mean(values):
    return statistics.mean(values)


def fail_rate(selected):
    return sum(b.result == "FAIL" for b in selected) / len(selected)


def test_affected_line_peak_and_tal_shift_up(case):
    summary, window = case
    base = boards(summary, AFFECTED, BASELINE["start_h"], BASELINE["end_h"])
    hit = boards(summary, AFFECTED, window["start_h"], window["end_h"])

    assert 244 <= mean(b.peak_c for b in base) <= 247
    assert 251 <= mean(b.peak_c for b in hit) <= 254
    assert mean(b.tal_s for b in hit) - mean(b.tal_s for b in base) >= 8


def test_affected_line_returns_to_normal_after_revert(case):
    summary, window = case
    after = boards(summary, AFFECTED, window["end_h"] + 0.5, window["end_h"] + 4)
    assert 244 <= mean(b.peak_c for b in after) <= 247


def test_control_line_stays_stable(case):
    summary, window = case
    base = boards(summary, CONTROL, BASELINE["start_h"], BASELINE["end_h"])
    hit = boards(summary, CONTROL, window["start_h"], window["end_h"])

    assert abs(mean(b.peak_c for b in hit) - mean(b.peak_c for b in base)) < 1.0
    assert abs(mean(b.tal_s for b in hit) - mean(b.tal_s for b in base)) < 2.0


def test_defect_rate_rises_on_affected_line_only(case):
    summary, window = case
    affected = fail_rate(boards(summary, AFFECTED, window["start_h"], window["end_h"]))
    control = fail_rate(boards(summary, CONTROL, window["start_h"], window["end_h"]))
    baseline = fail_rate(
        boards(summary, AFFECTED, BASELINE["start_h"], BASELINE["end_h"])
        + boards(summary, CONTROL, BASELINE["start_h"], BASELINE["end_h"])
    )

    assert affected >= 0.04
    assert control < 0.03
    assert baseline < 0.03


def test_recipe_changes_only_on_affected_line(case):
    summary, window = case
    recipes = {r["id"]: r for r in summary.rows("recipe")}
    changes = [e for e in summary.updates if e.table == "recipe"]

    assert {recipes[e.id]["line_code"] for e in changes} == {AFFECTED}
    hours = [(e.at - summary.start_utc).total_seconds() / 3600 for e in changes]
    assert hours == [window["start_h"], window["end_h"]]
    assert [e.fields["recipe_version"] for e in changes] == [2, 3]
    assert [e.fields["peak_setpoint_c"] for e in changes] == [252, 245]


def test_shared_batch_distractor_starts_just_before_window(case):
    summary, window = case
    lines_per_batch: dict = {}
    first_use: dict = {}
    for board in summary.boards.values():
        lines_per_batch.setdefault(board.batch_id, set()).add(board.line_code)
        first_use.setdefault((board.batch_id, board.line_code), board.hour)

    shared = [batch for batch, lines in lines_per_batch.items() if lines == {AFFECTED, CONTROL}]
    assert len(shared) == 1
    for line in (AFFECTED, CONTROL):
        start = first_use[(shared[0], line)]
        assert window["start_h"] - 0.5 <= start < window["start_h"]


def test_free_text_does_not_reveal_the_scenario(smoke_summary, full_s1_summary):
    forbidden = ("s1", "scenario", "root cause", "ground truth", "incident", "injected")
    for summary in (smoke_summary, full_s1_summary):
        for event in summary.inserts:
            for value in event.row.values():
                if isinstance(value, str):
                    assert not any(word in value.lower() for word in forbidden), value
        for event in summary.updates:
            for value in event.fields.values():
                if isinstance(value, str):
                    assert not any(word in value.lower() for word in forbidden), value
