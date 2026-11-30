import dataclasses
from collections import Counter

from simulation_summary import summarize

from smt_trace.simulator.ids import row_id
from smt_trace.simulator.preset import load_preset
from smt_trace.simulator.profile import SAMPLES_PER_BOARD
from smt_trace.simulator.repository import AUDIT_COLUMNS, CODE_COLUMN, REFERENCES


def short_preset(**changes):
    return dataclasses.replace(load_preset("smoke"), duration_h=2, **changes)


def test_same_seed_and_preset_give_identical_stream(smoke_summary):
    assert summarize(load_preset("smoke")).digest == smoke_summary.digest


def test_full_preset_is_deterministic():
    preset = dataclasses.replace(load_preset("full"), duration_h=3)
    assert summarize(preset).digest == summarize(preset).digest


def test_different_seed_changes_ids_and_values():
    a = summarize(short_preset())
    b = summarize(short_preset(seed=12345))

    assert a.digest != b.digest
    assert not set(a.boards) & set(b.boards)
    codes_a = [r["board_code"] for r in a.rows("mes_production")]
    codes_b = [r["board_code"] for r in b.rows("mes_production")]
    assert codes_a == codes_b  # codes come from counters, ids from the seed
    peaks_a = [board.peak_c for board in a.boards.values()]
    peaks_b = [board.peak_c for board in b.boards.values()]
    assert peaks_a != peaks_b


def test_smoke_volume(smoke_summary):
    counts = Counter(e.table for e in smoke_summary.inserts)
    assert counts["mes_production"] == 1440
    assert counts["qc_inspection"] == 1440
    assert counts["recipe"] == 2
    assert all(board.samples == SAMPLES_PER_BOARD for board in smoke_summary.boards.values())
    assert smoke_summary.telemetry_count == 1440 * SAMPLES_PER_BOARD
    assert len(smoke_summary.event_ids) == smoke_summary.telemetry_count
    assert smoke_summary.telemetry_ok


def test_events_are_in_simulated_time_order(smoke_summary):
    assert smoke_summary.times_ordered


def test_ids_are_uuid5_of_seed_table_and_code(smoke_summary):
    seed = load_preset("smoke").seed
    for event in smoke_summary.inserts:
        code = event.row[CODE_COLUMN[event.table]]
        assert event.row["id"] == row_id(seed, event.table, code)


def test_codes_and_ids_are_unique(smoke_summary):
    for table, code_column in CODE_COLUMN.items():
        rows = smoke_summary.rows(table)
        assert len({r["id"] for r in rows}) == len(rows)
        assert len({r[code_column] for r in rows}) == len(rows)


def test_rows_carry_no_audit_columns(smoke_summary):
    for event in smoke_summary.inserts:
        assert not AUDIT_COLUMNS & set(event.row)
    for event in smoke_summary.updates:
        assert not AUDIT_COLUMNS & set(event.fields)


def test_logical_references_resolve(smoke_summary):
    ids = {table: {r["id"] for r in smoke_summary.rows(table)} for table in CODE_COLUMN}
    for table, columns in REFERENCES.items():
        for row in smoke_summary.rows(table):
            for column, target in columns.items():
                assert row[column] in ids[target]
    for event in smoke_summary.updates:
        assert event.id in ids[event.table]


def test_batch_lifecycle(smoke_summary):
    statuses: dict = {}
    for event in smoke_summary.inserts:
        if event.table == "erp_material_batch":
            statuses[event.row["id"]] = [event.row["status"]]
    for event in smoke_summary.updates:
        if event.table == "erp_material_batch":
            statuses[event.id].append(event.fields["status"])
    for history in statuses.values():
        assert history in (["RELEASED", "IN_USE"], ["RELEASED", "IN_USE", "CONSUMED"])


def test_times_use_the_right_clock(smoke_summary):
    start = load_preset("smoke").start_utc
    first_board = smoke_summary.rows("mes_production")[0]
    assert first_board["reflow_start_local"].tzinfo is None
    assert first_board["reflow_start_local"] == start.replace(tzinfo=None).replace(hour=8)
    recipe = smoke_summary.rows("recipe")[0]
    assert recipe["effective_at_utc"] == start.replace(tzinfo=None)
