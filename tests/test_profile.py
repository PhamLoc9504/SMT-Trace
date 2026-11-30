import random

import pytest

from smt_trace.simulator.profile import (
    LIQUIDUS_C,
    SAMPLE_INTERVAL_S,
    SAMPLES_PER_BOARD,
    ZONE_COUNT,
    board_profile,
)


@pytest.mark.parametrize("seed", range(20))
def test_baseline_profile_is_within_illustrative_spec(seed):
    samples = board_profile(random.Random(seed), 245, 190, 80)
    temps = [s.board_temp_c for s in samples]

    assert len(samples) == SAMPLES_PER_BOARD
    assert 235 <= max(temps) <= 250
    assert 45 <= SAMPLE_INTERVAL_S * sum(t >= LIQUIDUS_C for t in temps) <= 90

    t150 = next(s.elapsed_s for s in samples if s.board_temp_c >= 150)
    t200 = next(s.elapsed_s for s in samples if s.board_temp_c >= 200)
    assert 60 <= t200 - t150 <= 120

    step = 10 // SAMPLE_INTERVAL_S
    max_ramp = max((temps[i + step] - temps[i]) / 10 for i in range(len(temps) - step))
    assert max_ramp <= 3.0


def test_zones_follow_conveyor_and_cover_the_oven():
    samples = board_profile(random.Random(0), 245, 190, 80)
    zones = [s.zone_no for s in samples]
    assert zones == sorted(zones)
    assert (zones[0], zones[-1]) == (1, ZONE_COUNT)


def test_higher_peak_setpoint_raises_peak_and_tal():
    normal = board_profile(random.Random(7), 245, 190, 80)
    hot = board_profile(random.Random(7), 252, 190, 80)

    def tal(samples):
        return sum(s.board_temp_c >= LIQUIDUS_C for s in samples) * SAMPLE_INTERVAL_S

    assert max(s.board_temp_c for s in hot) - max(s.board_temp_c for s in normal) > 5
    assert tal(hot) - tal(normal) >= 8
