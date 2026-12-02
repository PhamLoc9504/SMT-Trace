"""S3 signature in the generated `full` data, checked against ground truth (tests only).

The SMT-02 oven blower wears: fan speed falls gradually, the board peak drifts down and spreads,
cold-joint failures rise late in the window, an alarm is only reset, and the corrective repair
restores everything. SMT-03 is the control line; a routine batch rollover on SMT-02 inside the
window is the distractor.
"""

import statistics
from pathlib import Path

import yaml

GROUND_TRUTH = yaml.safe_load(
    (Path(__file__).parents[1] / "scenarios" / "ground_truth.yaml").read_text(encoding="utf-8")
)
S3 = next(s for s in GROUND_TRUTH["scenarios"] if s["id"] == "S3")
WINDOW = S3["windows"]["full"]
START, END = WINDOW["start_h"], WINDOW["end_h"]
QUARTER = (END - START) / 4
BASELINE = GROUND_TRUTH["baseline"]
AFFECTED = S3["affected_lines"][0]
CONTROL = S3["control_lines"][0]
COLD_DEFECTS = {"COLD_JOINT", "NON_WETTING"}


def boards(summary, line, start_h, end_h):
    selected = [
        b for b in summary.boards.values() if b.line_code == line and start_h <= b.hour < end_h
    ]
    return sorted(selected, key=lambda b: b.hour)


def baseline(summary, line):
    return boards(summary, line, BASELINE["start_h"], BASELINE["end_h"])


def mean(values):
    return statistics.mean(values)


def fail_rate(selected):
    return sum(b.result == "FAIL" for b in selected) / len(selected)


def hours_after_start(summary, naive_utc):
    return (naive_utc - summary.start_utc.replace(tzinfo=None)).total_seconds() / 3600


def test_fan_speed_falls_gradually_then_the_repair_restores_it(full_s3_summary):
    base = mean(b.fan_rpm for b in baseline(full_s3_summary, AFFECTED))
    first = mean(b.fan_rpm for b in boards(full_s3_summary, AFFECTED, START, START + 1))
    last = mean(b.fan_rpm for b in boards(full_s3_summary, AFFECTED, END - 2, END))
    after = mean(b.fan_rpm for b in boards(full_s3_summary, AFFECTED, END, END + 4))
    blocks = [
        mean(b.fan_rpm for b in boards(full_s3_summary, AFFECTED, h, h + 4))
        for h in range(START, END, 4)
    ]

    assert abs(first - base) / base < 0.01
    assert last <= 0.85 * base
    assert all(later < earlier for earlier, later in zip(blocks, blocks[1:], strict=False))
    assert abs(after - base) / base < 0.01


def test_peak_drifts_down_and_spreads_then_recovers(full_s3_summary):
    base = baseline(full_s3_summary, AFFECTED)
    first = boards(full_s3_summary, AFFECTED, START, START + 1)
    late = boards(full_s3_summary, AFFECTED, END - QUARTER, END)
    after = boards(full_s3_summary, AFFECTED, END, END + 4)
    base_peak = mean(b.peak_c for b in base)

    assert abs(mean(b.peak_c for b in first) - base_peak) < 1
    assert base_peak - mean(b.peak_c for b in late) >= 5
    assert statistics.stdev(b.peak_c for b in late) >= 1.5 * statistics.stdev(
        b.peak_c for b in base
    )
    assert mean(b.tal_s for b in late) < mean(b.tal_s for b in base)
    assert abs(mean(b.peak_c for b in after) - base_peak) < 1


def low_signals(summary):
    """Western Electric rules on the low side of baseline-frozen I-chart limits, as Gold
    computes them: (hour, rule 1, rule 2 or 3) per window point, in reflow order."""
    base = [b.peak_c for b in baseline(summary, AFFECTED)]
    center = mean(base)
    sigma = mean(abs(a - b) for a, b in zip(base[1:], base, strict=False)) / 1.128
    z = [(b.hour, (b.peak_c - center) / sigma) for b in boards(summary, AFFECTED, START, END)]
    out = []
    for i, (hour, value) in enumerate(z):
        last3 = [v for _, v in z[max(0, i - 2) : i + 1]]
        last5 = [v for _, v in z[max(0, i - 4) : i + 1]]
        rule_2 = value < -2 and sum(v < -2 for v in last3) >= 2
        rule_3 = value < -1 and sum(v < -1 for v in last5) >= 4
        out.append((hour, value < -3, rule_2 or rule_3))
    return out


def sustained_onset(signals, index, share=0.3):
    """First window hour in which at least `share` of the points carry the signal (an isolated
    noise point does not count)."""
    per_hour: dict[int, list[bool]] = {}
    for point in signals:
        per_hour.setdefault(int(point[0]), []).append(point[index])
    return next(h for h, flags in sorted(per_hour.items()) if sum(flags) >= share * len(flags))


def test_drift_raises_trend_rules_before_rule_1(full_s3_summary):
    signals = low_signals(full_s3_summary)
    trend_onset = sustained_onset(signals, 2)
    rule_1_onset = sustained_onset(signals, 1)

    assert rule_1_onset - trend_onset >= 3
    assert trend_onset - START >= 2  # a gradual drift, not a step at the window start


def test_cold_failures_rise_late_in_the_window(full_s3_summary):
    base = baseline(full_s3_summary, AFFECTED)
    early = boards(full_s3_summary, AFFECTED, START, START + QUARTER)
    late = boards(full_s3_summary, AFFECTED, END - QUARTER, END)
    after = boards(full_s3_summary, AFFECTED, END, END + 4)
    late_fails = [b.defect_code for b in late if b.result == "FAIL"]

    assert fail_rate(base) < 0.03
    assert fail_rate(early) < 0.03
    assert fail_rate(late) >= 0.04
    assert sum(code in COLD_DEFECTS for code in late_fails) > len(late_fails) / 2
    assert fail_rate(after) < 0.03


def test_control_line_does_not_move(full_s3_summary):
    base = baseline(full_s3_summary, CONTROL)
    hit = boards(full_s3_summary, CONTROL, START, END)

    assert abs(mean(b.fan_rpm for b in hit) - mean(b.fan_rpm for b in base)) < 5
    assert abs(mean(b.peak_c for b in hit) - mean(b.peak_c for b in base)) < 1
    assert fail_rate(hit) < 0.03
    assert not any(b.defect_code in COLD_DEFECTS for b in hit)


def test_alarm_then_repair_on_the_affected_line_only(full_s3_summary):
    entries = [
        (hours_after_start(full_s3_summary, r["started_at_utc"]), r)
        for r in full_s3_summary.rows("maintenance_log")
    ]
    in_window = [(h, r) for h, r in entries if START <= h <= END]
    unplanned = [(h, r) for h, r in in_window if r["event_type"] != "PREVENTIVE"]

    assert {r["line_code"] for _, r in unplanned} == {AFFECTED}
    alarms = [h for h, r in unplanned if r["event_type"] == "INSPECTION"]
    repairs = [h for h, r in unplanned if r["event_type"] == "CORRECTIVE"]
    assert repairs == [END]
    assert alarms and all(START < h < END for h in alarms)


def test_distractor_batch_rollover_comes_after_the_drift_started(full_s3_summary):
    affected = boards(full_s3_summary, AFFECTED, START, END + 1)
    switches = [
        b.hour for a, b in zip(affected, affected[1:], strict=False) if a.batch_id != b.batch_id
    ]
    assert len(switches) == 1
    rollover = switches[0]
    assert START < rollover < END
    before = boards(full_s3_summary, AFFECTED, rollover - 1, rollover)
    base_peak = mean(b.peak_c for b in baseline(full_s3_summary, AFFECTED))
    assert base_peak - mean(b.peak_c for b in before) > 1


def test_free_text_does_not_name_the_scenario(full_s3_summary):
    texts = [r["description"] or "" for r in full_s3_summary.rows("maintenance_log")]
    texts += [r["changed_by"] or "" for r in full_s3_summary.rows("recipe")]
    assert not any(
        word in t.lower() for t in texts for word in ("s3", "scenario", "degrad", "wear")
    )
