"""Applies generated events: OLTP rows through the repository, telemetry to Kafka.

OLTP writes are committed in one UnitOfWork per simulated hour. Telemetry for that hour is
produced and flushed after the commit.
"""

import json
import logging
import time
from collections import Counter, defaultdict
from datetime import datetime

from confluent_kafka import Producer
from confluent_kafka.admin import AdminClient, NewTopic
from psycopg import sql

from smt_trace.common.result import ResultObject
from smt_trace.common.uow import UnitOfWork
from smt_trace.simulator import repository
from smt_trace.simulator.generator import Event, Insert, Telemetry, Update, generate
from smt_trace.simulator.preset import Preset

logger = logging.getLogger(__name__)

ACTOR = "simulator"
TELEMETRY_TOPIC = "smt.telemetry.reflow"
TELEMETRY_PARTITIONS = 2


def run(preset: Preset, dsn: str, bootstrap: str, speed: float | None) -> ResultObject:
    """Replay a preset. `speed=None` means as fast as possible; otherwise a time multiplier."""
    try:
        occupied = _non_empty_tables(dsn)
        if occupied:
            return ResultObject(
                False,
                data=occupied,
                message="OLTP tables are not empty; a replay needs empty volumes "
                "(docker compose down -v)",
                error="not empty",
            )
        _ensure_topic(bootstrap)
        writer = _Writer(dsn, bootstrap)
        writer.replay(preset, speed)
    except Exception as exc:
        logger.exception("simulation failed")
        return ResultObject(False, message=f"simulation {preset.name} failed", error=str(exc))

    return ResultObject(
        True,
        data=writer.stats(),
        message=f"simulation {preset.name} done (seed {preset.seed}, {preset.duration_h:g} h)",
    )


def _non_empty_tables(dsn: str) -> list[str]:
    with UnitOfWork(dsn) as uow:
        return [
            table
            for table in repository.TABLES
            if uow.conn.execute(
                sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(sql.Identifier(table))
            ).fetchone()[0]
        ]


def _ensure_topic(bootstrap: str) -> None:
    admin = AdminClient({"bootstrap.servers": bootstrap})
    if TELEMETRY_TOPIC in admin.list_topics(timeout=10).topics:
        return
    topic = NewTopic(TELEMETRY_TOPIC, num_partitions=TELEMETRY_PARTITIONS, replication_factor=1)
    admin.create_topics([topic])[TELEMETRY_TOPIC].result(timeout=15)
    logger.info("created topic %s", TELEMETRY_TOPIC)


class _Writer:
    def __init__(self, dsn: str, bootstrap: str) -> None:
        self.dsn = dsn
        self.producer = Producer(
            {
                "bootstrap.servers": bootstrap,
                "linger.ms": 20,
                "compression.type": "lz4",
                "enable.idempotence": True,
            }
        )
        self.delivery_errors: list[str] = []
        self.live_ids: dict[str, set] = defaultdict(set)
        self.inserts: Counter[str] = Counter()
        self.updates: Counter[str] = Counter()
        self.messages = 0

    def stats(self) -> dict:
        return {
            "inserts": dict(self.inserts),
            "updates": dict(self.updates),
            "telemetry_messages": self.messages,
        }

    def replay(self, preset: Preset, speed: float | None) -> None:
        wall_start = time.monotonic()
        batch: list[Event] = []
        batch_hour: datetime | None = None
        for event in generate(preset):
            hour = event.at.replace(minute=0, second=0, microsecond=0)
            if batch and hour != batch_hour:
                self._write(batch)
                batch = []
            if speed is not None:
                due = wall_start + (event.at - preset.start_utc).total_seconds() / speed
                wait = due - time.monotonic()
                if wait > 0:
                    if batch:
                        self._write(batch)
                        batch = []
                    time.sleep(wait)
            if not batch:
                batch_hour = hour
            batch.append(event)
        if batch:
            self._write(batch)

    def _write(self, events: list[Event]) -> None:
        with UnitOfWork(self.dsn) as uow:
            for event in events:
                if isinstance(event, Insert):
                    repository.check_references(event.table, event.row, self.live_ids)
                    repository.insert_row(uow, event.table, event.row, ACTOR)
                    self.live_ids[event.table].add(event.row["id"])
                    self.inserts[event.table] += 1
                elif isinstance(event, Update):
                    if event.id not in self.live_ids[event.table]:
                        raise ValueError(f"update of unknown {event.table} id {event.id}")
                    repository.update_row(uow, event.table, event.id, event.fields, ACTOR)
                    self.updates[event.table] += 1

        for event in events:
            if isinstance(event, Telemetry):
                for message in event.messages:
                    self._produce(event.line_code, message)
                self.producer.poll(0)
        remaining = self.producer.flush(60)
        if remaining or self.delivery_errors:
            raise RuntimeError(
                f"telemetry delivery failed: {remaining} pending, errors {self.delivery_errors[:3]}"
            )
        logger.info("committed up to %s", events[-1].at.isoformat())

    def _produce(self, key: str, message: dict) -> None:
        value = json.dumps(message, separators=(",", ":")).encode()
        while True:
            try:
                self.producer.produce(
                    TELEMETRY_TOPIC, key=key.encode(), value=value, on_delivery=self._on_delivery
                )
                self.messages += 1
                return
            except BufferError:
                self.producer.poll(0.5)

    def _on_delivery(self, err, _msg) -> None:
        if err is not None:
            self.delivery_errors.append(str(err))
