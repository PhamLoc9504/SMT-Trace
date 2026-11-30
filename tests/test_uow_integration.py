"""Real commit and rollback against the DWH. Run with `uv run --env-file .env pytest`."""

import os
import uuid

import pytest

from smt_trace.common.config import dwh_dsn
from smt_trace.common.uow import UnitOfWork

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("POSTGRES_DWH_PASSWORD"), reason="no database configured"
    ),
]


@pytest.fixture
def table():
    name = f"uow_test_{uuid.uuid4().hex}"
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(f"CREATE TABLE public.{name} (value int)")
    yield f"public.{name}"
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(f"DROP TABLE public.{name}")


def count(table: str) -> int:
    with UnitOfWork(dwh_dsn()) as uow:
        return uow.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_commit_persists(table):
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(f"INSERT INTO {table} VALUES (1)")

    assert count(table) == 1


def test_error_rolls_back(table):
    with pytest.raises(ValueError), UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(f"INSERT INTO {table} VALUES (1)")
        raise ValueError("abort")

    assert count(table) == 0
