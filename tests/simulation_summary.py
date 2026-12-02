"""Streams generator events into a compact summary, so tests do not hold all telemetry."""

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from smt_trace.simulator.generator import Insert, Telemetry, Update, generate
from smt_trace.simulator.preset import Preset
from smt_trace.simulator.profile import LIQUIDUS_C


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
    defect_code: str | None = None
    void_pct: float | None = None
    fan_rpm: float | None = None  # mean of the non-null samples


@dataclass
class Summary:
    digest: str
    start_utc: datetime
    inserts: list[Insert] = field(default_factory=list)  # non-telemetry rows only
    updates: list[Update] = field(default_factory=list)
    boards: dict = field(default_factory=dict)  # board id -> Board
    event_ids: set = field(default_factory=set)
    telemetry_count: int = 0  # unique samples (what Silver keeps)
    message_count: int = 0  # messages produced, duplicates included
    duplicates: int = 0
    duplicates_identical: bool = True
    nulls: Counter = field(default_factory=Counter)  # field name -> null values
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
                board = summary.boards[row["board_id"]]
                board.result, board.defect_code = row["result"], row["defect_code"]
                board.void_pct = None if row["void_pct"] is None else float(row["void_pct"])
                summary.nulls["void_pct"] += row["void_pct"] is None
            elif event.table == "erp_material_batch":
                summary.nulls["supplier"] += row["supplier"] is None
        elif isinstance(event, Update):
            summary.updates.append(event)
        elif isinstance(event, Telemetry):
            # Deduplicate on event_id as Silver does; a duplicate must be an identical copy.
            unique: dict[str, dict] = {}
            for m in event.messages:
                if m["event_id"] in unique:
                    summary.duplicates += 1
                    summary.duplicates_identical &= m == unique[m["event_id"]]
                else:
                    unique[m["event_id"]] = m
            messages = list(unique.values())
            summary.message_count += len(event.messages)
            for name in ("board_temp_c", "fan_rpm"):
                summary.nulls[name] += sum(m[name] is None for m in messages)
            # The generator emits a board's telemetry right after its mes_production insert.
            board_id = next(reversed(summary.boards))
            if messages[0]["board_id"] != str(board_id):
                summary.telemetry_ok = False
            board = summary.boards[board_id]
            board.peak_c, board.tal_s = _peak_and_tal(messages)
            board.samples = len(messages)
            fans = [m["fan_rpm"] for m in messages if m["fan_rpm"] is not None]
            board.fan_rpm = sum(fans) / len(fans) if fans else None
            summary.telemetry_count += len(messages)
            for seq, m in enumerate(messages, 1):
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


def _peak_and_tal(messages: list[dict]) -> tuple[float, float]:
    """Silver's rule: non-null samples only; each covers the time until the next non-null one
    (the last covers 0 s). Without nulls TAL is 2 s per sample at or above liquidus."""
    valid = [(m["elapsed_s"], m["board_temp_c"]) for m in messages if m["board_temp_c"] is not None]
    tal = sum(
        nxt[0] - cur[0] for cur, nxt in zip(valid, valid[1:], strict=False) if cur[1] >= LIQUIDUS_C
    )
    return max(t for _, t in valid), tal


def _canonical(event) -> dict:
    if isinstance(event, Insert):
        return {"insert": event.table, "at": event.at, "row": event.row}
    if isinstance(event, Update):
        return {"update": event.table, "at": event.at, "id": event.id, "fields": event.fields}
    return {"telemetry": event.line_code, "at": event.at, "messages": event.messages}


def count_faults(preset: Preset) -> dict[str, int]:
    """Injected fault counts, streamed (no telemetry kept), in ground_truth.yaml's terms."""
    counts: Counter = Counter()
    for event in generate(preset):
        if isinstance(event, Telemetry):
            seen: set[str] = set()
            for m in event.messages:
                if m["event_id"] in seen:
                    counts["duplicate_telemetry"] += 1
                    continue
                seen.add(m["event_id"])
                counts["null_board_temp_c"] += m["board_temp_c"] is None
                counts["null_fan_rpm"] += m["fan_rpm"] is None
        elif isinstance(event, Insert) and event.table == "qc_inspection":
            counts["null_void_pct"] += event.row["void_pct"] is None
            counts["late_qc"] += event.late
        elif isinstance(event, Insert) and event.table == "erp_material_batch":
            counts["null_supplier"] += event.row["supplier"] is None
    keys = (
        "duplicate_telemetry",
        "null_board_temp_c",
        "null_fan_rpm",
        "null_void_pct",
        "null_supplier",
        "late_qc",
    )
    return {key: counts[key] for key in keys}
