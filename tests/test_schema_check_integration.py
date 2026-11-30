import os
import uuid

import pytest

from smt_trace.common.config import dwh_dsn, oltp_dsn
from smt_trace.common.schema_check import find_foreign_keys
from smt_trace.common.uow import UnitOfWork

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.environ.get("POSTGRES_OLTP_PASSWORD") and os.environ.get("POSTGRES_DWH_PASSWORD")),
        reason="no database configured",
    ),
]


def test_project_databases_have_no_foreign_keys():
    for dsn in (oltp_dsn(), dwh_dsn()):
        result = find_foreign_keys(dsn)
        assert result.success, result.data


@pytest.fixture
def tables_with_fk():
    suffix = uuid.uuid4().hex[:12]
    parent, child = f"public.fk_parent_{suffix}", f"public.fk_child_{suffix}"
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(f"CREATE TABLE {parent} (id int PRIMARY KEY)")
        uow.conn.execute(f"CREATE TABLE {child} (parent_id int REFERENCES {parent} (id))")
    yield child
    with UnitOfWork(dwh_dsn()) as uow:
        uow.conn.execute(f"DROP TABLE {child}")
        uow.conn.execute(f"DROP TABLE {parent}")


def test_check_detects_a_foreign_key(tables_with_fk):
    result = find_foreign_keys(dwh_dsn())
    assert not result.success
    assert [table for table, _ in result.data] == [tables_with_fk.removeprefix("public.")]
