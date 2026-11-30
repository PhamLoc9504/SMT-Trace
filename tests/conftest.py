import dataclasses
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from simulation_summary import summarize  # noqa: E402

from smt_trace.simulator.preset import load_preset  # noqa: E402


@pytest.fixture(scope="session")
def smoke_summary():
    return summarize(load_preset("smoke"))


@pytest.fixture(scope="session")
def full_s1_summary():
    """The full preset cut after its S1 window, to keep the test run short."""
    return summarize(dataclasses.replace(load_preset("full"), duration_h=44))
