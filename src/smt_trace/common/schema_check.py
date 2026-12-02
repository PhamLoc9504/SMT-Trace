"""Schema check: fails only if a FOREIGN KEY exists in a project schema. Checks nothing else."""

import logging

from smt_trace.common.result import ResultObject
from smt_trace.common.uow import UnitOfWork

logger = logging.getLogger(__name__)

PROJECT_SCHEMAS = ("public", "bronze", "silver", "gold", "audit")

_FK_QUERY = """
select conrelid::regclass::text, conname
from pg_constraint
where contype = 'f'
  and connamespace::regnamespace::text = any(%s)
order by 1, 2
"""


def find_foreign_keys(dsn: str) -> ResultObject:
    """success=True when no FOREIGN KEY exists; otherwise data lists (table, constraint)."""
    try:
        with UnitOfWork(dsn) as uow:
            rows = uow.conn.execute(_FK_QUERY, (list(PROJECT_SCHEMAS),)).fetchall()
    except Exception as exc:
        logger.exception("schema check failed")
        return ResultObject(False, message="schema check could not run", error=str(exc))

    if rows:
        return ResultObject(
            False, data=rows, message=f"{len(rows)} foreign key(s) found", error="foreign keys"
        )
    return ResultObject(True, data=[], message="no foreign keys")
