"""Preset files (`scenarios/<name>.yaml`): seed, duration and a plain timeline of process events.

Presets describe what happens on the shop floor, not why. They never name a scenario.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

SCENARIOS_DIR = Path(__file__).resolve().parents[3] / "scenarios"
PRESET_NAMES = ("smoke", "full")


@dataclass(frozen=True)
class Line:
    line_code: str
    offset_min: float


@dataclass(frozen=True)
class RecipeSettings:
    peak_setpoint_c: float
    soak_setpoint_c: float
    conveyor_speed_cm_min: float
    changed_by: str


@dataclass(frozen=True)
class RecipeChange:
    at_h: float
    line_code: str
    peak_setpoint_c: float
    changed_by: str


@dataclass(frozen=True)
class BatchStart:
    at_h: float
    line_codes: tuple[str, ...]


@dataclass(frozen=True)
class Maintenance:
    at_h: float
    line_code: str
    equipment_code: str
    event_type: str
    description: str
    duration_min: float


@dataclass(frozen=True)
class Faults:
    """Injected data faults, in percent. A preset without a `faults:` section injects none."""

    duplicate_telemetry_pct: float = 0.0  # a telemetry message is produced twice
    null_pct: float = 0.0  # an eligible value (board_temp_c, fan_rpm, void_pct, supplier) is null


@dataclass(frozen=True)
class Preset:
    name: str
    seed: int
    start_utc: datetime
    duration_h: float
    speed: str
    board_interval_min: float
    product_code: str
    lines: tuple[Line, ...]
    recipe: RecipeSettings
    recipe_changes: tuple[RecipeChange, ...]
    batch_starts: tuple[BatchStart, ...]
    maintenance: tuple[Maintenance, ...]
    faults: Faults = Faults()


def load_preset(name: str, directory: Path = SCENARIOS_DIR) -> Preset:
    if name not in PRESET_NAMES:
        raise ValueError(f"unknown preset {name!r}, expected one of {PRESET_NAMES}")
    raw = yaml.safe_load((directory / f"{name}.yaml").read_text(encoding="utf-8"))

    start = datetime.fromisoformat(raw["start_utc"].replace("Z", "+00:00")).astimezone(UTC)
    return Preset(
        name=name,
        seed=int(raw["seed"]),
        start_utc=start,
        duration_h=float(raw["duration_h"]),
        speed=str(raw["speed"]),
        board_interval_min=float(raw["board_interval_min"]),
        product_code=raw["product_code"],
        lines=tuple(Line(**item) for item in raw["lines"]),
        recipe=RecipeSettings(**raw["recipe"]),
        recipe_changes=tuple(RecipeChange(**item) for item in raw["recipe_changes"]),
        batch_starts=tuple(
            BatchStart(at_h=item["at_h"], line_codes=tuple(item["line_codes"]))
            for item in raw["batch_starts"]
        ),
        maintenance=tuple(Maintenance(**item) for item in raw["maintenance"]),
        faults=Faults(**raw.get("faults", {})),
    )
