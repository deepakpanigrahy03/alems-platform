"""Fixed idle reference: values come from the config; per_session reads the pre window."""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extensions.thermal_exposure.analysis import exposure_run as XR  # noqa: E402

FIXED = {"idle_reference": {"mode": "fixed", "source": "test", "temperature_c": 47.8,
                            "power_mw": {"gpu": 12472, "cpu_p": 1179}}}


def _con():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE te_idle_window (session_id INTEGER, phase TEXT, sensor_name TEXT, channel_name TEXT, "
                "median_value REAL)")
    con.execute("INSERT INTO te_idle_window VALUES (1, 'pre', 'zone:6', NULL, 55.0)")
    con.execute("INSERT INTO te_idle_window VALUES (1, 'pre', NULL, 'rail:8', 14100.0)")
    return con


def test_absent_block_means_per_session():
    assert XR.idle_reference({})["mode"] == "per_session"


def test_fixed_needs_values():
    with pytest.raises(ValueError):
        XR.idle_reference({"idle_reference": {"mode": "fixed", "temperature_c": 47.8}})
    with pytest.raises(ValueError):
        XR.idle_reference({"idle_reference": {"mode": "other"}})


def test_fixed_values_ignore_the_warm_pre_window():
    ref = XR.idle_reference(FIXED)
    con = _con()
    assert XR.idle_value(con, 1, "zone:6", ref) == 47.8
    assert XR.idle_value(con, 1, "rail:8", ref, "gpu") == 12472
    assert XR.idle_value(con, 1, "rail:10", ref, "dla") is None      # not in the reference: no value, never 0


def test_per_session_reads_the_pre_window():
    ref = XR.idle_reference({})
    con = _con()
    assert XR.idle_value(con, 1, "zone:6", ref) == 55.0
    assert XR.idle_value(con, 1, "rail:8", ref, "gpu") == 14100.0
