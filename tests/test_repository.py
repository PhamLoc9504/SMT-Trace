"""Repository rules that are checked before any SQL runs (no database needed)."""

import uuid

import pytest

from smt_trace.simulator import repository


class NoDatabase:
    @property
    def conn(self):
        raise AssertionError("validation should fail before touching the database")


def recipe_row(**extra):
    return {"id": uuid.uuid4(), "recipe_code": "RCP-T", "line_code": "SMT-02", **extra}


@pytest.mark.parametrize("column", sorted(repository.AUDIT_COLUMNS))
def test_insert_rejects_caller_supplied_audit_columns(column):
    with pytest.raises(ValueError, match="audit"):
        repository.insert_row(NoDatabase(), "recipe", recipe_row(**{column: "x"}), "test")


def test_insert_needs_id_and_code():
    with pytest.raises(ValueError, match="needs id"):
        repository.insert_row(NoDatabase(), "recipe", {"recipe_code": "RCP-T"}, "test")


@pytest.mark.parametrize("column", ["id", "recipe_code", "update_by", "is_delete"])
def test_update_rejects_key_code_and_audit_columns(column):
    with pytest.raises(ValueError, match="protected"):
        repository.update_row(NoDatabase(), "recipe", uuid.uuid4(), {column: "x"}, "test")


def test_soft_delete_needs_business_time():
    with pytest.raises(ValueError, match="business time"):
        repository.soft_delete(NoDatabase(), "recipe", uuid.uuid4(), {}, "test")


def test_unknown_table_is_rejected():
    with pytest.raises(ValueError, match="unknown OLTP table"):
        repository.insert_row(NoDatabase(), "pg_class", {"id": 1}, "test")


def test_reference_check():
    recipe_id, batch_id = uuid.uuid4(), uuid.uuid4()
    live = {"recipe": {recipe_id}, "erp_material_batch": {batch_id}}
    repository.check_references(
        "mes_production", {"recipe_id": recipe_id, "material_batch_id": batch_id}, live
    )
    with pytest.raises(ValueError, match="not found in erp_material_batch"):
        repository.check_references(
            "mes_production", {"recipe_id": recipe_id, "material_batch_id": uuid.uuid4()}, live
        )


def test_repository_source_has_no_hard_delete():
    source = open(repository.__file__, encoding="utf-8").read()
    assert "DELETE FROM" not in source.upper()
