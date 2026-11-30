"""Fail if any FOREIGN KEY exists in the OLTP or DWH project schemas.

Usage: `uv run --env-file .env python scripts/check_schema.py`
"""

import sys

from smt_trace.common.config import dwh_dsn, oltp_dsn
from smt_trace.common.schema_check import find_foreign_keys

if __name__ == "__main__":
    ok = True
    for name, dsn in (("oltp", oltp_dsn()), ("dwh", dwh_dsn())):
        result = find_foreign_keys(dsn)
        print(f"{name}: {result.message}")
        for table, constraint in result.data or []:
            print(f"  {table}: {constraint}")
        if result.error and not result.data:
            print(f"  {result.error}")
        ok = ok and result.success
    sys.exit(0 if ok else 1)
