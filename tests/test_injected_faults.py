"""Injected data faults (preset `faults:`): duplicates, nulls and late QC, checked against
ground truth.

The simulator never reads ground truth; these tests keep `injected_faults` in
scenarios/ground_truth.yaml equal to what the generator emits.
"""

import dataclasses
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from simulation_summary import count_faults, summarize

from smt_trace.simulator.generator import Insert, Telemetry, generate
from smt_trace.simulator.preset import Faults, Preset, load_preset

GROUND_TRUTH = yaml.safe_load(
    (Path(__file__).parents[1] / "scenarios" / "ground_truth.yaml").read_text(encoding="utf-8")
)
# Digest of the smoke event stream before faults existed (Phase 1). Zero faults must match it.
PHASE1_SMOKE_DIGEST = "2e4e5b0c1a84cf60bef064356a80696ecbef5ee369e09b23400b0e449f111913"
NULLABLE_TELEMETRY = {"board_temp_c", "fan_rpm"}


def short(faults: Faults) -> Preset:
    return dataclasses.replace(load_preset("smoke"), duration_h=2, faults=faults)


@pytest.mark.parametrize("preset", ["smoke", "full"])
def test_counts_match_ground_truth(preset):
    expected = GROUND_TRUTH["injected_faults"][preset]
    counts = count_faults(load_preset(preset))

    assert counts == {key: expected[key] for key in counts}


def test_presets_inject_the_required_rates():
    for name in ("smoke", "full"):
        assert load_preset(name).faults == Faults(
            duplicate_telemetry_pct=2, null_pct=1, late_qc_pct=5
        )


def test_zero_faults_reproduce_the_phase1_stream():
    preset = dataclasses.replace(load_preset("smoke"), faults=Faults())
    assert summarize(preset).digest == PHASE1_SMOKE_DIGEST


def test_observed_rates_are_close_to_the_preset(smoke_summary):
    unique = smoke_summary.telemetry_count
    assert 0.017 < smoke_summary.duplicates / unique < 0.023
    for name in NULLABLE_TELEMETRY:
        assert 0.008 < smoke_summary.nulls[name] / unique < 0.012


def test_duplicates_are_identical_copies(smoke_summary):
    assert smoke_summary.duplicates > 0
    assert smoke_summary.duplicates_identical
    assert smoke_summary.message_count == smoke_summary.telemetry_count + smoke_summary.duplicates


def test_nulls_only_in_eligible_telemetry_fields():
    for event in generate(short(Faults(duplicate_telemetry_pct=2, null_pct=1))):
        if isinstance(event, Telemetry):
            for message in event.messages:
                assert {k for k, v in message.items() if v is None} <= NULLABLE_TELEMETRY


def test_faults_do_not_change_the_underlying_data():
    """Same ids, rows and QC results; every non-null telemetry value equals the clean one."""
    clean = list(generate(short(Faults())))
    faulty = list(generate(short(Faults(duplicate_telemetry_pct=2, null_pct=1))))

    def split(events):
        rows = [e for e in events if not isinstance(e, Telemetry)]
        samples = {m["event_id"]: m for e in events if isinstance(e, Telemetry) for m in e.messages}
        return rows, samples

    clean_rows, clean_samples = split(clean)
    faulty_rows, faulty_samples = split(faulty)
    assert len(clean_rows) == len(faulty_rows)
    for a, b in zip(clean_rows, faulty_rows, strict=True):
        fields_a = getattr(a, "row", None) or a.fields
        fields_b = getattr(b, "row", None) or b.fields
        changed = {k for k in fields_a if fields_a[k] != fields_b[k]}
        assert changed <= {"void_pct", "supplier"}
        assert all(fields_b[k] is None for k in changed)
    assert clean_samples.keys() == faulty_samples.keys()
    for event_id, message in faulty_samples.items():
        for key, value in message.items():
            if value is not None:
                assert value == clean_samples[event_id][key]


def _qc_inserts(events) -> list[Insert]:
    return [e for e in events if isinstance(e, Insert) and e.table == "qc_inspection"]


def test_late_qc_rate_is_close_to_the_preset():
    late = GROUND_TRUTH["injected_faults"]["full"]["late_qc"]
    assert 0.04 < late / 7200 < 0.06


def test_late_qc_moves_only_the_entry_time():
    """Same inspections, results and inspection times; a late record only reaches the system
    2-12 h later (received_at_local) and is emitted then. Nothing else in the stream changes."""
    clean = list(generate(short(Faults())))
    faulty = list(generate(short(Faults(late_qc_pct=5))))
    clean_qc = {e.row["id"]: e for e in _qc_inserts(clean)}
    faulty_qc = _qc_inserts(faulty)

    assert clean_qc.keys() == {e.row["id"] for e in faulty_qc}
    late = [e for e in faulty_qc if e.late]
    assert late
    for event in faulty_qc:
        original = clean_qc[event.row["id"]]
        changed = {k for k in original.row if original.row[k] != event.row[k]}
        if not event.late:
            assert (changed, event.at) == (set(), original.at)
            continue
        delay = event.row["received_at_local"] - event.row["inspected_at_local"]
        assert changed == {"received_at_local"}
        assert timedelta(hours=2) <= delay <= timedelta(hours=12)
        assert event.at == original.at + delay
    others = [e for e in faulty if not (isinstance(e, Insert) and e.table == "qc_inspection")]
    assert others == [e for e in clean if e not in clean_qc.values()]
    assert [e.at for e in faulty] == sorted(e.at for e in faulty)
