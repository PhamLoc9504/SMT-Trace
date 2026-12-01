"""Pure event generator: preset in, OLTP and telemetry events out, in simulated-time order.

No I/O and no wall-clock time. Every random value comes from a generator seeded by
`seed|concern|entity`, so values do not depend on event order or on other concerns.
"""

import heapq
import itertools
import random
import uuid
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from smt_trace.simulator.ids import row_id
from smt_trace.simulator.preset import BatchStart, Maintenance, Preset, RecipeChange
from smt_trace.simulator.profile import board_profile

PLANT_UTC_OFFSET = timedelta(hours=8)  # MES and QC store naive UTC+8 plant time
MATERIAL_TYPE = "SAC305 solder paste"
SUPPLIERS = ("Northbridge Solder Materials", "Kestrel Electronic Alloys")
BOARDS_PER_WORK_ORDER = 240
BATCH_LEAD_TIME = timedelta(hours=2)
QC_DELAY = timedelta(minutes=15)
QC_ENTRY_DELAY = timedelta(minutes=1)

# QC model: failure probability follows the board's measured peak, not any scenario flag.
BASE_FAIL_P = 0.01
HOT_FAIL_P = 0.07
HOT_ONSET_C = 247.0
HOT_FULL_C = 252.0
DEFECTS_NORMAL = ("INSUFFICIENT_SOLDER", "TOMBSTONE", "BRIDGING", "SOLDER_BALL")
DEFECTS_HOT = ("COMPONENT_DISCOLORATION", "BRIDGING", "PAD_LIFT")
VOID_MEAN_PCT = 8.0
VOID_SIGMA_PCT = 2.0

# Injected faults (preset `faults:`). Each has its own random generator, so enabling one never
# changes process values, QC results or another fault. Nothing here names a scenario.
NULLABLE_TELEMETRY = ("board_temp_c", "fan_rpm")

# Same-time ordering: material arrives, recipes apply, batches switch, then production.
P_BATCH_RECEIVE, P_RECIPE, P_BATCH_START, P_MAINTENANCE, P_BOARD, P_QC = range(6)


@dataclass(frozen=True)
class Insert:
    at: datetime
    table: str
    row: dict[str, Any]


@dataclass(frozen=True)
class Update:
    at: datetime
    table: str
    id: uuid.UUID
    fields: dict[str, Any]


@dataclass(frozen=True)
class Telemetry:
    at: datetime
    line_code: str
    messages: list[dict[str, Any]]


Event = Insert | Update | Telemetry


@dataclass
class _Recipe:
    id: uuid.UUID
    version: int
    peak_setpoint_c: float
    soak_setpoint_c: float
    conveyor_speed_cm_min: float


def generate(preset: Preset) -> Iterator[Event]:
    return _Generator(preset).run()


def _utc(at: datetime) -> datetime:
    """Naive UTC for `*_utc` TIMESTAMP columns."""
    return at.replace(tzinfo=None)


def _local(at: datetime) -> datetime:
    """Naive UTC+8 for `*_local` TIMESTAMP columns."""
    return (at + PLANT_UTC_OFFSET).replace(tzinfo=None)


def _iso_z(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _short(code: str) -> str:
    return code.replace("PCB-", "").replace("-", "")


class _Generator:
    def __init__(self, preset: Preset) -> None:
        self.p = preset
        self.seed = preset.seed
        self.product_short = _short(preset.product_code)
        self._heap: list = []
        self._seq = itertools.count()
        self.recipes: dict[str, _Recipe] = {}
        self.batch_ids: dict[str, uuid.UUID] = {}
        self.line_batch: dict[str, str] = {}
        self.batch_users: dict[str, set[str]] = defaultdict(set)
        self.board_count: dict[str, int] = defaultdict(int)
        self.maintenance_count: dict[str, int] = defaultdict(int)
        self.null_p = preset.faults.null_pct / 100
        self.duplicate_p = preset.faults.duplicate_telemetry_pct / 100

    def _null(self, entity: str) -> bool:
        """One null decision for a single-valued field of `entity` (its own generator)."""
        return (
            self.null_p > 0 and random.Random(f"{self.seed}|nulls|{entity}").random() < self.null_p
        )

    def _at(self, hours: float) -> datetime:
        return self.p.start_utc + timedelta(hours=hours)

    def _push(self, at: datetime, priority: int, kind: str, payload: Any) -> None:
        heapq.heappush(self._heap, (at, priority, next(self._seq), kind, payload))

    def _schedule(self) -> None:
        for line in self.p.lines:
            self._push(self._at(0), P_RECIPE, "recipe_init", line.line_code)
        for change in self.p.recipe_changes:
            self._push(self._at(change.at_h), P_RECIPE, "recipe_change", change)
        starts = sorted(self.p.batch_starts, key=lambda b: b.at_h)
        for number, start in enumerate(starts, 1):
            code = f"SP-{number:04d}"
            self._push(self._at(start.at_h) - BATCH_LEAD_TIME, P_BATCH_RECEIVE, "batch", code)
            self._push(self._at(start.at_h), P_BATCH_START, "batch_start", (code, start))
        for item in self.p.maintenance:
            self._push(self._at(item.at_h), P_MAINTENANCE, "maintenance", item)

        end_min = self.p.duration_h * 60
        for line in self.p.lines:
            minute = line.offset_min
            while minute < end_min:
                at = self.p.start_utc + timedelta(minutes=minute)
                self._push(at, P_BOARD, "board", line.line_code)
                minute += self.p.board_interval_min

    def run(self) -> Iterator[Event]:
        self._schedule()
        handlers = {
            "recipe_init": self._recipe_init,
            "recipe_change": self._recipe_change,
            "batch": self._batch_receive,
            "batch_start": self._batch_start,
            "maintenance": self._maintenance_start,
            "maintenance_end": self._maintenance_end,
            "board": self._board,
            "qc": self._qc,
        }
        while self._heap:
            at, _priority, _seq, kind, payload = heapq.heappop(self._heap)
            yield from handlers[kind](at, payload)

    # recipe ---------------------------------------------------------------

    def _recipe_init(self, at: datetime, line_code: str) -> Iterator[Event]:
        code = f"RCP-{self.product_short}-{_short(line_code)}"
        settings = self.p.recipe
        recipe = _Recipe(
            id=row_id(self.seed, "recipe", code),
            version=1,
            peak_setpoint_c=settings.peak_setpoint_c,
            soak_setpoint_c=settings.soak_setpoint_c,
            conveyor_speed_cm_min=settings.conveyor_speed_cm_min,
        )
        self.recipes[line_code] = recipe
        yield Insert(
            at,
            "recipe",
            {
                "id": recipe.id,
                "recipe_code": code,
                "line_code": line_code,
                "product_code": self.p.product_code,
                "recipe_version": recipe.version,
                "peak_setpoint_c": recipe.peak_setpoint_c,
                "soak_setpoint_c": recipe.soak_setpoint_c,
                "conveyor_speed_cm_min": recipe.conveyor_speed_cm_min,
                "changed_by": settings.changed_by,
                "effective_at_utc": _utc(at),
            },
        )

    def _recipe_change(self, at: datetime, change: RecipeChange) -> Iterator[Event]:
        recipe = self.recipes[change.line_code]
        recipe.version += 1
        recipe.peak_setpoint_c = change.peak_setpoint_c
        yield Update(
            at,
            "recipe",
            recipe.id,
            {
                "recipe_version": recipe.version,
                "peak_setpoint_c": recipe.peak_setpoint_c,
                "changed_by": change.changed_by,
                "effective_at_utc": _utc(at),
            },
        )

    # material batches -----------------------------------------------------

    def _batch_receive(self, at: datetime, code: str) -> Iterator[Event]:
        rng = random.Random(f"{self.seed}|batch|{code}")
        batch_id = row_id(self.seed, "erp_material_batch", code)
        self.batch_ids[code] = batch_id
        yield Insert(
            at,
            "erp_material_batch",
            {
                "id": batch_id,
                "batch_code": code,
                "material_type": MATERIAL_TYPE,
                "supplier": None if self._null(code) else rng.choice(SUPPLIERS),
                "status": "RELEASED",
                "received_at_utc": _utc(at),
                "status_changed_at_utc": _utc(at),
            },
        )

    def _batch_start(self, at: datetime, payload: tuple[str, BatchStart]) -> Iterator[Event]:
        code, start = payload
        yield Update(
            at,
            "erp_material_batch",
            self.batch_ids[code],
            {
                "status": "IN_USE",
                "status_changed_at_utc": _utc(at),
            },
        )
        for line_code in start.line_codes:
            previous = self.line_batch.get(line_code)
            if previous is not None:
                self.batch_users[previous].discard(line_code)
                if not self.batch_users[previous]:
                    yield Update(
                        at,
                        "erp_material_batch",
                        self.batch_ids[previous],
                        {
                            "status": "CONSUMED",
                            "status_changed_at_utc": _utc(at),
                        },
                    )
            self.line_batch[line_code] = code
            self.batch_users[code].add(line_code)

    # maintenance ----------------------------------------------------------

    def _maintenance_start(self, at: datetime, item: Maintenance) -> Iterator[Event]:
        self.maintenance_count[item.line_code] += 1
        code = f"MNT-{_short(item.line_code)}-{self.maintenance_count[item.line_code]:04d}"
        maintenance_id = row_id(self.seed, "maintenance_log", code)
        yield Insert(
            at,
            "maintenance_log",
            {
                "id": maintenance_id,
                "maintenance_code": code,
                "line_code": item.line_code,
                "equipment_code": item.equipment_code,
                "event_type": item.event_type,
                "description": item.description,
                "started_at_utc": _utc(at),
                "ended_at_utc": None,
                "recorded_at_utc": _utc(at),
            },
        )
        end = at + timedelta(minutes=item.duration_min)
        self._push(end, P_MAINTENANCE, "maintenance_end", maintenance_id)

    def _maintenance_end(self, at: datetime, maintenance_id: uuid.UUID) -> Iterator[Event]:
        yield Update(
            at,
            "maintenance_log",
            maintenance_id,
            {
                "ended_at_utc": _utc(at),
                "recorded_at_utc": _utc(at),
            },
        )

    # production -----------------------------------------------------------

    def _board(self, at: datetime, line_code: str) -> Iterator[Event]:
        if line_code not in self.line_batch:
            raise ValueError(f"no material batch on {line_code} at {at}; check batch_starts")
        self.board_count[line_code] += 1
        number = self.board_count[line_code]
        line_short = _short(line_code)
        board_code = f"{self.product_short}-{line_short}-{number:06d}"
        board_id = row_id(self.seed, "mes_production", board_code)
        recipe = self.recipes[line_code]
        work_order = (number - 1) // BOARDS_PER_WORK_ORDER + 1

        yield Insert(
            at,
            "mes_production",
            {
                "id": board_id,
                "board_code": board_code,
                "work_order_code": f"WO-{line_short}-{work_order:04d}",
                "line_code": line_code,
                "product_code": self.p.product_code,
                "recipe_id": recipe.id,
                "material_batch_id": self.batch_ids[self.line_batch[line_code]],
                "reflow_start_local": _local(at),
            },
        )

        samples = board_profile(
            random.Random(f"{self.seed}|process|{board_code}"),
            recipe.peak_setpoint_c,
            recipe.soak_setpoint_c,
            recipe.conveyor_speed_cm_min,
        )
        board_id_text = str(board_id)
        messages = [
            {
                "event_id": f"{board_code}-{seq}",
                "board_id": board_id_text,
                "board_code": board_code,
                "line_code": line_code,
                "sample_seq": seq,
                "elapsed_s": s.elapsed_s,
                "sample_ts_utc": _iso_z(at + timedelta(seconds=s.elapsed_s)),
                "board_temp_c": s.board_temp_c,
                "zone_no": s.zone_no,
                "zone_setpoint_c": s.zone_setpoint_c,
                "zone_actual_c": s.zone_actual_c,
                "fan_rpm": s.fan_rpm,
            }
            for seq, s in enumerate(samples, 1)
        ]
        yield Telemetry(at, line_code, self._inject_telemetry_faults(board_code, messages))

        # QC follows the true peak of the profile, not the (possibly nulled) telemetry.
        peak = max(s.board_temp_c for s in samples)
        self._push(at + QC_DELAY, P_QC, "qc", (board_id, board_code, peak))

    def _inject_telemetry_faults(
        self, board_code: str, messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Nulls in eligible fields, then duplicates: a duplicate follows its original and is an
        identical copy (same event_id), as an at-least-once producer retry would send it."""
        if self.null_p > 0:
            nulls = random.Random(f"{self.seed}|nulls|{board_code}")
            for message in messages:
                for name in NULLABLE_TELEMETRY:
                    if nulls.random() < self.null_p:
                        message[name] = None
        if self.duplicate_p > 0:
            duplicates = random.Random(f"{self.seed}|duplicates|{board_code}")
            messages = [
                copy
                for message in messages
                for copy in (
                    (message, dict(message))
                    if duplicates.random() < self.duplicate_p
                    else (message,)
                )
            ]
        return messages

    def _qc(self, at: datetime, payload: tuple[uuid.UUID, str, float]) -> Iterator[Event]:
        board_id, board_code, peak = payload
        rng = random.Random(f"{self.seed}|qc|{board_code}")
        heat = min(1.0, max(0.0, (peak - HOT_ONSET_C) / (HOT_FULL_C - HOT_ONSET_C)))
        draw = rng.random()
        if draw < BASE_FAIL_P:
            result, defect = "FAIL", rng.choice(DEFECTS_NORMAL)
        elif draw < BASE_FAIL_P + HOT_FAIL_P * heat:
            result, defect = "FAIL", rng.choice(DEFECTS_HOT)
        else:
            result, defect = "PASS", None
        void_pct = round(max(0.0, rng.gauss(VOID_MEAN_PCT, VOID_SIGMA_PCT)), 2)  # always drawn
        code = f"QC-{board_code}-1"
        yield Insert(
            at,
            "qc_inspection",
            {
                "id": row_id(self.seed, "qc_inspection", code),
                "inspection_code": code,
                "board_id": board_id,
                "result": result,
                "defect_code": defect,
                "void_pct": None if self._null(code) else void_pct,
                "inspected_at_local": _local(at),
                "received_at_local": _local(at + QC_ENTRY_DELAY),
            },
        )
