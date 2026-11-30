"""Debezium PostgreSQL connector: config, and idempotent registration via the Connect API."""

import json
import time
import urllib.error
import urllib.request

from smt_trace.common.result import ResultObject
from smt_trace.simulator.repository import TABLES

CONNECTOR_NAME = "smt-oltp"
TOPIC_PREFIX = "smt"
SLOT_NAME = "smt_oltp"
PUBLICATION_NAME = "smt_oltp"


def cdc_topics() -> list[str]:
    return [f"{TOPIC_PREFIX}.public.{table}" for table in TABLES]


def connector_config(db_host: str, db_port: str, user: str, password: str, dbname: str) -> dict:
    """Connector settings. The host and port are as Kafka Connect sees the OLTP database."""
    return {
        "connector.class": "io.debezium.connector.postgresql.PostgresConnector",
        "tasks.max": "1",
        "database.hostname": db_host,
        "database.port": db_port,
        "database.user": user,
        "database.password": password,
        "database.dbname": dbname,
        "topic.prefix": TOPIC_PREFIX,
        "plugin.name": "pgoutput",
        "slot.name": SLOT_NAME,
        "publication.name": PUBLICATION_NAME,
        "publication.autocreate.mode": "filtered",
        "schema.include.list": "public",
        "table.include.list": ",".join(f"public.{table}" for table in TABLES),
        "snapshot.mode": "initial",
        # The default encodes NUMERIC as base64 bytes.
        "decimal.handling.mode": "double",
        # Soft delete only; a hard delete still arrives as op='d' with `before`.
        "tombstones.on.delete": "false",
        "topic.creation.default.partitions": "1",
        "topic.creation.default.replication.factor": "1",
    }


def _request(method: str, url: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def register_connector(connect_url: str, config: dict, timeout_s: float = 90) -> ResultObject:
    """Create or update the connector (PUT is idempotent), then wait until it is RUNNING."""
    base = f"{connect_url.rstrip('/')}/connectors/{CONNECTOR_NAME}"
    try:
        status, body = _request("PUT", f"{base}/config", config)
        if status not in (200, 201):
            return ResultObject(
                False, message="connector config rejected", error=f"HTTP {status}: {body}"
            )
        action = "created" if status == 201 else "updated"

        deadline = time.monotonic() + timeout_s
        state: dict = {}
        while time.monotonic() < deadline:
            status, state = _request("GET", f"{base}/status")
            if status == 200:
                connector_state = state["connector"]["state"]
                task_states = [task["state"] for task in state.get("tasks", [])]
                if connector_state == "FAILED" or "FAILED" in task_states:
                    traces = [t.get("trace", "") for t in state.get("tasks", [])]
                    trace = state["connector"].get("trace") or next(filter(None, traces), "")
                    return ResultObject(
                        False, data=state, message="connector failed", error=trace[:2000]
                    )
                if connector_state == "RUNNING" and task_states == ["RUNNING"]:
                    return ResultObject(
                        True, data=state, message=f"connector {CONNECTOR_NAME} {action}, RUNNING"
                    )
            time.sleep(2)
        return ResultObject(
            False, data=state, message="connector not RUNNING in time", error=str(state)
        )
    except Exception as exc:
        return ResultObject(False, message="connector registration failed", error=repr(exc))
