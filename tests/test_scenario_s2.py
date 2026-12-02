"""S2 signature in the generated `full` data, checked against ground truth (tests only).

A paste batch with a latent defect runs on both lines: thermal metrics stay put, voids and paste
defects rise on both lines, QA quarantines the batch, and a maintenance entry on one line is the
distractor.
"""

import statistics
from pathlib import Path

import pytest
import yaml

GROUND_TRUTH = yaml.safe_load(
    (Path(__file__).parents[1] / "scenarios" / "ground_truth.yaml").read_text(encoding="utf-8")
)
S2 = next(s for s in GROUND_TRUTH["scenarios"] if s["id"] == "S2")
WINDOW = S2["windows"]["full"]
BASELINE = GROUND_TRUTH["baseline"]
LINES = S2["affected_lines"]
PASTE_DEFECTS = {"SOLDER_BALL", "EXCESS_VOIDING"}


def boards(summary, line, start_h, end_h):
    return [b for b in summary.boards.values() if b.line_code == line and start_h <= b.hour < end_h]


def window(summary, line):
    return boards(summary, line, WINDOW["start_h"], WINDOW["end_h"])


def baseline(summary, line):
    return boards(summary, line, BASELINE["start_h"], BASELINE["end_h"])


def fail_rate(selected):
    return sum(b.result == "FAIL" for b in selected) / len(selected)


def mean_void(selected):
    return statistics.mean(b.void_pct for b in selected if b.void_pct is not None)


def s2_batch(summary):
    """The one batch every affected line used throughout the window."""
    used = {b.batch_id for line in LINES for b in window(summary, line)}
    assert len(used) == 1, used
    return used.pop()


def test_both_lines_share_one_batch_for_the_whole_window(full_s2_summary):
    s2_batch(full_s2_summary)
    for line in LINES:
        assert len(window(full_s2_summary, line)) == 240


@pytest.mark.parametrize("line", LINES)
def test_thermal_metrics_do_not_move(full_s2_summary, line):
    base, hit = baseline(full_s2_summary, line), window(full_s2_summary, line)
    assert abs(statistics.mean(b.peak_c for b in hit) - statistics.mean(b.peak_c for b in base)) < 1
    assert abs(statistics.mean(b.tal_s for b in hit) - statistics.mean(b.tal_s for b in base)) < 2


@pytest.mark.parametrize("line", LINES)
def test_voids_and_paste_defects_rise_on_both_lines(full_s2_summary, line):
    base, hit = baseline(full_s2_summary, line), window(full_s2_summary, line)
    assert fail_rate(hit) >= 0.04
    assert fail_rate(base) < 0.03
    assert mean_void(hit) >= mean_void(base) + 4
    failed = [b.defect_code for b in hit if b.result == "FAIL"]
    assert sum(code in PASTE_DEFECTS for code in failed) > len(failed) / 2


def test_batch_is_quarantined_not_consumed_and_never_used_after(full_s2_summary):
    batch_id = s2_batch(full_s2_summary)
    statuses = [
        (u.at, u.fields["status"])
        for u in full_s2_summary.updates
        if u.table == "erp_material_batch" and u.id == batch_id
    ]
    assert [s for _, s in statuses] == ["IN_USE", "QUARANTINED"]
    quarantined_at = statuses[-1][0]
    hours = (quarantined_at - full_s2_summary.start_utc).total_seconds() / 3600
    assert hours == WINDOW["end_h"]
    assert all(b.hour < hours for b in full_s2_summary.boards.values() if b.batch_id == batch_id)


def test_distractor_maintenance_is_on_one_line_only(full_s2_summary):
    in_window = [
        r
        for r in full_s2_summary.rows("maintenance_log")
        if WINDOW["start_h"]
        <= (r["started_at_utc"] - full_s2_summary.start_utc.replace(tzinfo=None)).total_seconds()
        / 3600
        < WINDOW["end_h"]
    ]
    assert len({r["line_code"] for r in in_window}) == 1


def test_free_text_does_not_name_the_scenario(full_s2_summary):
    texts = [r["description"] or "" for r in full_s2_summary.rows("maintenance_log")]
    texts += [r["supplier"] or "" for r in full_s2_summary.rows("erp_material_batch")]
    assert not any(word in t.lower() for t in texts for word in ("s2", "defect", "scenario"))
