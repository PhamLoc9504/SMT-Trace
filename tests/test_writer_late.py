"""Hold and release of late QC records: the writer's event selection (no database)."""

import dataclasses

from smt_trace.simulator.generator import Insert, generate
from smt_trace.simulator.preset import load_preset
from smt_trace.simulator.writer import select_events


def test_hold_and_release_split_the_stream():
    preset = dataclasses.replace(load_preset("smoke"), duration_h=4)
    events = list(generate(preset))
    held = list(select_events(events, "hold"))
    released = list(select_events(events, "release"))

    assert list(select_events(events, "write")) == events
    assert released and all(isinstance(e, Insert) and e.late for e in released)
    assert not any(isinstance(e, Insert) and e.late for e in held)
    assert len(held) + len(released) == len(events)
    assert sorted(held + released, key=events.index) == events
