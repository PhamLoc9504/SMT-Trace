"""Streams generator events into a compact summary, so tests do not hold all telemetry."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime

from smt_trace.simulator.generator import Insert, Telemetry, Update, generate
from smt_trace.simulator.preset import Preset
from smt_trace.simulator.profile import LIQUIDUS_C, SAMPLE_INTERVAL_S


@dataclass
class Board:
    line_code: str
    hour: float
    recipe_id: object
    batch_id: object
    peak_c: float = 0.0
    tal_s: float = 0.0
    samples: int = 0
    result: str | None = None


@dataclass
class Summary:
    digest: str
    start_utc: datetime
    inserts: list[Insert] = field(default_factory=list)  # non-telemetry rows only
    updates: list[Update] = field(default_factory=list)
    boards: dict = field(default_factory=dict)  # board id -> Board
    event_ids: set = field(default_factory=set)
    telemetry_count: int = 0
    times_ordered: bool = True
    telemetry_ok: bool = True

    def rows(self, table: str) -> list[dict]:
        return [e.row for e in self.inserts if e.table == table]


def summarize(preset: Preset) -> Summary:
    sha = hashlib.sha256()
    summary = Summary(digest="", start_utc=preset.start_utc)
    last: datetime | None = None
    for event in generate(preset):
        sha.update(json.dumps(_canonical(event), default=str, sort_keys=True).encode())
        if last is not None and event.at < last:
            summary.times_ordered = False
        last = event.at
        hour = (event.at - preset.start_utc).total_seconds() / 3600

        if isinstance(event, Insert):
            summary.inserts.append(event)
            row = event.row
            if event.table == "mes_production":
                summary.boards[row["id"]] = Board(
                    row["line_code"], hour, row["recipe_id"], row["material_batch_id"]
                )
            elif event.table == "qc_inspection":
                summary.boards[row["board_id"]].result = row["result"]
        elif isinstance(event, Update):
            summary.updates.append(event)
        elif isinstance(event, Telemetry):
            temps = [m["board_temp_c"] for m in event.messages]
            # The generator emits a board's telemetry right after its mes_production insert.
            board_id = next(reversed(summary.boards))
            if event.messages[0]["board_id"] != str(board_id):
                summary.telemetry_ok = False
            board = summary.boards[board_id]
            board.peak_c = max(temps)
            board.tal_s = SAMPLE_INTERVAL_S * sum(t >= LIQUIDUS_C for t in temps)
            board.samples = len(temps)
            summary.telemetry_count += len(temps)
            for seq, m in enumerate(event.messages, 1):
                summary.event_ids.add(m["event_id"])
                if (
                    m["sample_seq"] != seq
                    or m["event_id"] != f"{m['board_code']}-{seq}"
                    or not m["sample_ts_utc"].endswith("Z")
                    or m["line_code"] != event.line_code
                ):
                    summary.telemetry_ok = False
    summary.digest = sha.hexdigest()
    return summary


def _canonical(event) -> dict:
    if isinstance(event, Insert):
        return {"insert": event.table, "at": event.at, "row": event.row}
    if isinstance(event, Update):
        return {"update": event.table, "at": event.at, "id": event.id, "fields": event.fields}
    return {"telemetry": event.line_code, "at": event.at, "messages": event.messages}
