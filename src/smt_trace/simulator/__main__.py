"""Usage: python -m smt_trace.simulator --preset smoke|full [--speed max|<multiplier>]"""

import argparse
import logging
import sys

from smt_trace.common.config import kafka_bootstrap, oltp_dsn
from smt_trace.simulator.preset import PRESET_NAMES, load_preset
from smt_trace.simulator.writer import run


def parse_speed(value: str) -> float | None:
    if value == "max":
        return None
    speed = float(value)
    if speed <= 0:
        raise ValueError("speed must be 'max' or a positive multiplier")
    return speed


def main() -> int:
    parser = argparse.ArgumentParser(prog="smt_trace.simulator")
    parser.add_argument("--preset", required=True, choices=PRESET_NAMES)
    parser.add_argument("--speed", help="'max' or a multiplier such as 60 (default: preset)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    preset = load_preset(args.preset)
    result = run(preset, oltp_dsn(), kafka_bootstrap(), parse_speed(args.speed or preset.speed))

    print(result.message)
    if result.data:
        print(result.data)
    if result.error:
        print(f"error: {result.error}")
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
