"""
Test: a sequencer session measures its own baseline once, and a failure never stops it.

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

from types import SimpleNamespace

from core.sequencer import benchmark


class _Loader:
    def __init__(self, s):
        self.s = s

    def get_settings(self):
        return self.s


def test_switch_off_measures_nothing():
    h = SimpleNamespace(baseline="old")
    benchmark._session_baseline(h, _Loader({"sequencer": {"session_baseline": False}}))
    assert h.baseline == "old"


def test_failure_keeps_stored_baseline():
    h = SimpleNamespace(baseline="old")   # no energy engine: measurement fails
    benchmark._session_baseline(h, _Loader({}))
    assert h.baseline == "old"
