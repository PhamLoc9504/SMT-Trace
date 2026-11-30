"""Register (or update) the Debezium connector for the 5 OLTP tables. Safe to rerun.

Run it after `docker compose up -d --wait` and BEFORE the simulator, so the replication
slot exists and every change is captured.

Usage: `uv run --env-file .env python scripts/register_connector.py`
"""

import os
import sys

from smt_trace.cdc import connector_config, register_connector
from smt_trace.common.config import connect_url

if __name__ == "__main__":
    config = connector_config(
        # Connect reaches the database over the Compose network, not through the host port.
        db_host="postgres-oltp",
        db_port="5432",
        user=os.environ.get("POSTGRES_OLTP_USER", "oltp"),
        password=os.environ.get("POSTGRES_OLTP_PASSWORD", ""),
        dbname=os.environ.get("POSTGRES_OLTP_DB", "oltp"),
    )
    if not config["database.password"]:
        print("POSTGRES_OLTP_PASSWORD is not set; run with --env-file .env")
        sys.exit(1)
    result = register_connector(connect_url(), config)
    print(result.message)
    if result.error:
        print(result.error)
    sys.exit(0 if result.success else 1)
