"""OLTP repository: the only code that writes OLTP rows.

- insert: caller supplies `id` (UUIDv5), business code and business columns; this sets `create_by`.
  `create_date` and `is_delete` take their defaults.
- update: sets `update_date = now()` and `update_by`.
- delete: soft only, an update with `is_delete = true`. There is no SQL DELETE here.
Business time columns are passed in by the caller (simulated clock), never `now()`.
"""

import uuid
from collections.abc import Mapping
from typing import Any

from psycopg import sql

from smt_trace.common.uow import UnitOfWork

AUDIT_COLUMNS = frozenset({"create_date", "create_by", "update_date", "update_by", "is_delete"})

CODE_COLUMN = {
    "mes_production": "board_code",
    "erp_material_batch": "batch_code",
    "qc_inspection": "inspection_code",
    "recipe": "recipe_code",
    "maintenance_log": "maintenance_code",
}

BUSINESS_COLUMNS = {
    "mes_production": frozenset(
        {
            "work_order_code",
            "line_code",
            "product_code",
            "recipe_id",
            "material_batch_id",
            "reflow_start_local",
        }
    ),
    "erp_material_batch": frozenset(
        {
            "material_type",
            "supplier",
            "status",
            "received_at_utc",
            "status_changed_at_utc",
        }
    ),
    "qc_inspection": frozenset(
        {
            "board_id",
            "result",
            "defect_code",
            "void_pct",
            "inspected_at_local",
            "received_at_local",
        }
    ),
    "recipe": frozenset(
        {
            "line_code",
            "product_code",
            "recipe_version",
            "peak_setpoint_c",
            "soak_setpoint_c",
            "conveyor_speed_cm_min",
            "changed_by",
            "effective_at_utc",
        }
    ),
    "maintenance_log": frozenset(
        {
            "line_code",
            "equipment_code",
            "event_type",
            "description",
            "started_at_utc",
            "ended_at_utc",
            "recorded_at_utc",
        }
    ),
}

# Logical references (no FOREIGN KEY): table -> column -> referenced table.
REFERENCES = {
    "mes_production": {"recipe_id": "recipe", "material_batch_id": "erp_material_batch"},
    "qc_inspection": {"board_id": "mes_production"},
}

TABLES = tuple(CODE_COLUMN)


def _check_table(table: str) -> None:
    if table not in CODE_COLUMN:
        raise ValueError(f"unknown OLTP table {table!r}")


def check_references(table: str, row: Mapping[str, Any], live_ids: Mapping[str, set]) -> None:
    """Raise if a referenced id is unknown or deleted. `live_ids` is the caller's cache."""
    for column, target in REFERENCES.get(table, {}).items():
        if row.get(column) not in live_ids.get(target, set()):
            raise ValueError(f"{table}.{column}={row.get(column)} not found in {target}")


def insert_row(uow: UnitOfWork, table: str, row: Mapping[str, Any], actor: str) -> None:
    _check_table(table)
    if "id" not in row or CODE_COLUMN[table] not in row:
        raise ValueError(f"{table} insert needs id and {CODE_COLUMN[table]}")
    unknown = set(row) - BUSINESS_COLUMNS[table] - {"id", CODE_COLUMN[table]}
    if unknown:
        raise ValueError(f"{table} insert has unknown or audit columns: {sorted(unknown)}")

    columns = [*row, "create_by"]
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(sql.Identifier(c) for c in columns),
        sql.SQL(", ").join([sql.Placeholder()] * len(columns)),
    )
    uow.conn.execute(query, [*row.values(), actor])


def update_row(
    uow: UnitOfWork,
    table: str,
    row_id: uuid.UUID,
    fields: Mapping[str, Any],
    actor: str,
) -> None:
    _check_table(table)
    if not fields:
        raise ValueError("update needs at least one business column")
    unknown = set(fields) - BUSINESS_COLUMNS[table]
    if unknown:
        raise ValueError(f"{table} update has unknown or protected columns: {sorted(unknown)}")
    _update(uow, table, row_id, dict(fields), actor)


def soft_delete(
    uow: UnitOfWork,
    table: str,
    row_id: uuid.UUID,
    business_time: Mapping[str, Any],
    actor: str,
) -> None:
    """Flag a row deleted. `business_time` sets the table's business time column."""
    _check_table(table)
    if not business_time or set(business_time) - BUSINESS_COLUMNS[table]:
        raise ValueError(f"soft delete on {table} needs its business time column")
    _update(uow, table, row_id, {**business_time, "is_delete": True}, actor)


def _update(uow: UnitOfWork, table: str, row_id: uuid.UUID, fields: dict, actor: str) -> None:
    assignments = [sql.SQL("{} = %s").format(sql.Identifier(c)) for c in fields]
    assignments += [sql.SQL("update_date = now()"), sql.SQL("update_by = %s")]
    query = sql.SQL("UPDATE {} SET {} WHERE id = %s").format(
        sql.Identifier(table), sql.SQL(", ").join(assignments)
    )
    cursor = uow.conn.execute(query, [*fields.values(), actor, row_id])
    if cursor.rowcount != 1:
        raise LookupError(f"{table} id {row_id} not found")
