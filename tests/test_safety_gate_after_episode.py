"""
Test: the start gate after an ended episode (sequencer plans with several profile blocks).

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0

Regression for the Dec 4 and Dec 5 hangs: an idle step after a profile block called the gate on the
ended guard and waited forever while the sensors were cool.
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.safety import hook
from core.safety.thermal_guard import GuardRefused, ThermalGuard, reading

_spec = importlib.util.spec_from_file_location("_tsg", Path(__file__).with_name("test_safety_guard.py"))
_tsg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tsg)
LIMIT_S = 3600            # simulated time after which a wait counts as forever


class Clock(object):
    def __init__(self):
        self.t0 = self.mono = 1_000_000_000

    def mono_ns(self):
        return self.mono

    def sleep(self, s):
        self.mono += int(s * 1e9)
        if self.mono - self.t0 > LIMIT_S * 1e9:
            raise AssertionError("gate waited over %d s of simulated time" % LIMIT_S)


class Src(object):
    name = "fake"

    def __init__(self, v):
        self.v = v

    def read(self, now):
        return [reading("fake", "gpu0", "slowdown_margin", self.v, "fresh", now)]


def _guard(clock, headroom=60.0):
    return ThermalGuard(dict(_tsg.CFG), [Src(headroom)], lambda ev: True, None, entry_path="test",
                        mono_ns=clock.mono_ns, utc_ns=clock.mono_ns, sleep=clock.sleep)


def test_gate_without_watchdog_reads_sensors_and_opens():
    clock = Clock()
    g = _guard(clock)
    g.open()                                   # no watchdog started: the gate must read by itself
    out = g.admit(links={"kind": "idle"})
    assert out["headroom_c"] == 60.0


def test_ended_episode_refuses_instead_of_waiting():
    clock = Clock()
    g = _guard(clock)
    g.open()
    g.close("completed")
    with pytest.raises(GuardRefused) as exc:
        g.admit(links={"kind": "idle"})
    assert exc.value.code == "episode_ended"


def test_hook_replaces_an_ended_guard(monkeypatch):
    made = []

    def factory(cfg, entry):
        g = SimpleNamespace(episode={"episode_id": "ep%d" % len(made), "ended_mono_ns": None},
                            open=lambda: None, start_watchdog=lambda: None)
        made.append(g)
        return g

    hook.reset()
    monkeypatch.setattr(hook, "load_settings", lambda: {"enabled": True})
    hook.set_factory(factory)
    try:
        first = hook.ensure_guard()
        first.episode["ended_mono_ns"] = 5     # what hook.close() leaves behind
        second = hook.ensure_guard()
        assert second is not first and len(made) == 2
    finally:
        hook.set_factory(None)
        hook.reset()
