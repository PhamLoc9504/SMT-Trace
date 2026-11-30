from smt_trace.simulator.ids import row_id


def test_same_inputs_give_same_uuid5():
    first = row_id(1, "mes_production", "X72-SMT03-000001")
    assert first == row_id(1, "mes_production", "X72-SMT03-000001")
    assert first.version == 5


def test_seed_and_table_change_the_id():
    base = row_id(1, "recipe", "RCP-X72-SMT03")
    assert row_id(2, "recipe", "RCP-X72-SMT03") != base
    assert row_id(1, "maintenance_log", "RCP-X72-SMT03") != base
