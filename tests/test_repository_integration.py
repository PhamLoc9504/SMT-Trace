"""Audit columns against the real OLTP schema. Everything runs in a rolled-back transaction."""

import os
import uuid
from datetime import datetime

import pytest

from smt_trace.common.config import oltp_dsn
from smt_trace.common.uow import UnitOfWork
from smt_trace.simulator import repository

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("POSTGRES_OLTP_PASSWORD"), reason="no database configured"
    ),
]


class Rollback(Exception):
    pass


AUDIT_QUERY = (
    "SELECT create_date, create_by, update_date, update_by, is_delete, effective_at_utc "
    "FROM recipe WHERE id = %s"
)


def test_insert_update_and_soft_delete_set_audit_columns():
    row_id = uuid.uuid4()  # test-only row, never committed
    code = f"RCP-TEST-{row_id.hex[:8]}"
    row = {
        "id": row_id,
        "recipe_code": code,
        "line_code": "SMT-02",
        "product_code": "PCB-X72",
        "recipe_version": 1,
        "peak_setpoint_c": 245,
        "soak_setpoint_c": 190,
        "conveyor_speed_cm_min": 80,
        "changed_by": "pe.test",
        "effective_at_utc": datetime(2026, 1, 5),
    }

    with pytest.raises(Rollback), UnitOfWork(oltp_dsn()) as uow:
        repository.insert_row(uow, "recipe", row, "tester")
        created, create_by, updated, update_by, deleted, _ = uow.conn.execute(
            AUDIT_QUERY, (row_id,)
        ).fetchone()
        assert created is not None and create_by == "tester"
        assert updated is None and update_by is None and deleted is False

        repository.update_row(
            uow,
            "recipe",
            row_id,
            {"recipe_version": 2, "effective_at_utc": datetime(2026, 1, 5, 12)},
            "editor",
        )
        _, create_by, updated, update_by, deleted, effective = uow.conn.execute(
            AUDIT_QUERY, (row_id,)
        ).fetchone()
        assert create_by == "tester" and updated is not None and update_by == "editor"
        assert effective == datetime(2026, 1, 5, 12) and deleted is False

        repository.soft_delete(
            uow, "recipe", row_id, {"effective_at_utc": datetime(2026, 1, 5, 13)}, "remover"
        )
        _, _, _, update_by, deleted, effective = uow.conn.execute(AUDIT_QUERY, (row_id,)).fetchone()
        assert deleted is True and update_by == "remover"
        assert effective == datetime(2026, 1, 5, 13)
        raise Rollback

    with UnitOfWork(oltp_dsn()) as uow:
        assert uow.conn.execute(AUDIT_QUERY, (row_id,)).fetchone() is None


def test_update_of_missing_row_fails():
    with pytest.raises(LookupError), UnitOfWork(oltp_dsn()) as uow:
        repository.update_row(uow, "recipe", uuid.uuid4(), {"recipe_version": 9}, "editor")


def test_all_tables_have_replica_identity_full():
    with UnitOfWork(oltp_dsn()) as uow:
        rows = uow.conn.execute(
            "SELECT relname, relreplident FROM pg_class "
            "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'"
        ).fetchall()
    identity = dict(rows)
    assert {table: identity.get(table) for table in repository.TABLES} == {
        table: "f" for table in repository.TABLES
    }
