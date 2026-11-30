"""Run the Streamlit app headless (AppTest) against the running DWH.

Needs the `dashboard` dependency group (part of `dev`) and `uv run --env-file .env pytest`.
"""

import os
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("POSTGRES_DWH_PASSWORD"), reason="no database configured"
    ),
]

APP = str(Path(__file__).parents[1] / "dashboard" / "app.py")


@pytest.mark.parametrize("metric", ["peak_temp_c", "tal_s", "ramp_rate_c_per_s"])
def test_app_renders_every_tab_without_errors(metric):
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    if metric != "peak_temp_c":
        at.sidebar.selectbox[0].select(metric).run()

    assert not at.exception
    assert not at.error, [e.value for e in at.error]
    assert [t.label for t in at.tabs] == [
        "SPC charts (I-MR)",
        "Root cause timeline",
        "Capability (Cp/Cpk)",
    ]


def test_app_shows_an_error_state_without_a_database(monkeypatch):
    import streamlit as st

    st.cache_data.clear()  # the cache is per process; earlier tests filled it with real data
    monkeypatch.setenv("POSTGRES_DWH_PORT", "1")
    monkeypatch.setenv("POSTGRES_DWH_HOST", "127.0.0.1")
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()

    assert not at.exception
    assert at.error
