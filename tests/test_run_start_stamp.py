"""
Run start and end stamps come from the engine's before and after marks, so
start_time_ns + pre_task_duration_ns is the task start (t0).
Author: Deepak Panigrahy. Date: 2026-11-28. Version: 1.0.0
"""
import time
from pathlib import Path
from types import SimpleNamespace as NS

from core.energy_engine import EnergyEngine

REPO = Path(__file__).resolve().parents[1]


def _fake_engine():
    e = NS(_bounds={})
    e._stamp = lambda mark, with_wall: EnergyEngine._stamp(e, mark, with_wall)
    return e


def test_before_and_after_marks_carry_wall_stamps():
    e = _fake_engine()
    for name in ("before", "t0", "t1", "after"):
        m = {}
        e._stamp(m, True)
        e._bounds[name] = dict(m, read=None)
        time.sleep(0.01)
    b = EnergyEngine.boundaries(e)
    assert b["before_ns"] is not None and b["after_ns"] is not None
    # start + pre (perf) lands on t0 (wall) within 1 ms
    rebuilt_t0 = b["before_ns"] + int(b["pre_s"] * 1e9)
    assert abs(rebuilt_t0 - b["t0_ns"]) < 1_000_000
    rebuilt_end = b["t1_ns"] + int(b["post_s"] * 1e9)
    assert abs(rebuilt_end - b["after_ns"]) < 1_000_000


def test_engine_marks_request_wall_stamps():
    src = (REPO / "core" / "energy_engine.py").read_text()
    assert 'self._mark("before", with_wall=True)' in src
    assert 'self._mark("after", with_wall=True, closing=True)' in src


def test_harness_run_stamps_are_the_marks():
    src = (REPO / "core" / "execution" / "harness.py").read_text()
    assert "run_start_dt.timestamp()" not in src
    assert "run_end_dt.timestamp()" not in src
    assert src.count('"start_time_ns": _bounds["before_ns"]') == 2
