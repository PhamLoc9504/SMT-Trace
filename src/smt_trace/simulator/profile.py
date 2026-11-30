"""Thermal profile of one board passing through the reflow oven.

Parametric shape: preheat ramp, soak, ramp to peak, short dwell, cooling. The board peak
follows the recipe peak setpoint with Gaussian noise, so a setpoint change moves the peak
and the time above liquidus together. Values are illustrative, not IPC-7530 mandated.
"""

import random
from dataclasses import dataclass

LIQUIDUS_C = 217.0  # SAC305
AMBIENT_C = 25.0
SOAK_START_C = 150.0
SOAK_END_C = 200.0
SAMPLE_INTERVAL_S = 2
SAMPLES_PER_BOARD = 165
OVEN_LENGTH_CM = 440.0
ZONE_COUNT = 8
COOLING_ZONE_SETPOINT_C = 120.0
FAN_RPM_NOMINAL = 2400.0

PREHEAT_RATE_C_PER_S = 1.4
SOAK_DURATION_S = 90.0
REFLOW_RATE_C_PER_S = 1.0
DWELL_S = 15.0
COOL_RATE_C_PER_S = 1.5

PEAK_SIGMA_C = 1.2
RATE_JITTER = 0.03
SAMPLE_NOISE_C = 0.3
ZONE_NOISE_C = 0.6
FAN_NOISE_RPM = 12.0


@dataclass(frozen=True)
class Sample:
    elapsed_s: int
    board_temp_c: float
    zone_no: int
    zone_setpoint_c: float
    zone_actual_c: float
    fan_rpm: int


def zone_setpoints(peak_setpoint_c: float, soak_setpoint_c: float) -> list[float]:
    """Zone 1-2 preheat, 3-5 soak, 6-7 reflow, 8 cooling."""
    return [
        soak_setpoint_c - 30,
        soak_setpoint_c - 10,
        soak_setpoint_c,
        soak_setpoint_c,
        soak_setpoint_c,
        peak_setpoint_c - 15,
        peak_setpoint_c + 10,
        COOLING_ZONE_SETPOINT_C,
    ]


def board_profile(
    rng: random.Random,
    peak_setpoint_c: float,
    soak_setpoint_c: float,
    conveyor_speed_cm_min: float,
) -> list[Sample]:
    preheat_rate = PREHEAT_RATE_C_PER_S * (1 + rng.gauss(0, RATE_JITTER))
    soak_s = SOAK_DURATION_S * (1 + rng.gauss(0, RATE_JITTER))
    reflow_rate = REFLOW_RATE_C_PER_S * (1 + rng.gauss(0, RATE_JITTER))
    cool_rate = COOL_RATE_C_PER_S * (1 + rng.gauss(0, RATE_JITTER))
    peak = peak_setpoint_c + rng.gauss(0, PEAK_SIGMA_C)

    t_soak = (SOAK_START_C - AMBIENT_C) / preheat_rate
    t_reflow = t_soak + soak_s
    t_peak = t_reflow + (peak - SOAK_END_C) / reflow_rate
    t_cool = t_peak + DWELL_S

    def target(t: float) -> float:
        if t < t_soak:
            return AMBIENT_C + preheat_rate * t
        if t < t_reflow:
            return SOAK_START_C + (SOAK_END_C - SOAK_START_C) * (t - t_soak) / soak_s
        if t < t_peak:
            return SOAK_END_C + reflow_rate * (t - t_reflow)
        if t < t_cool:
            return peak
        return max(AMBIENT_C, peak - cool_rate * (t - t_cool))

    zone_s = OVEN_LENGTH_CM / ZONE_COUNT / conveyor_speed_cm_min * 60
    setpoints = zone_setpoints(peak_setpoint_c, soak_setpoint_c)

    samples = []
    for i in range(SAMPLES_PER_BOARD):
        t = i * SAMPLE_INTERVAL_S
        zone_no = min(ZONE_COUNT, int(t // zone_s) + 1)
        setpoint = setpoints[zone_no - 1]
        samples.append(
            Sample(
                elapsed_s=t,
                board_temp_c=round(target(t) + rng.gauss(0, SAMPLE_NOISE_C), 2),
                zone_no=zone_no,
                zone_setpoint_c=round(setpoint, 2),
                zone_actual_c=round(setpoint + rng.gauss(0, ZONE_NOISE_C), 2),
                fan_rpm=round(FAN_RPM_NOMINAL + rng.gauss(0, FAN_NOISE_RPM)),
            )
        )
    return samples
