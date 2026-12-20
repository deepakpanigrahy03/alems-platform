"""
tests/test_b15_sampling_during_call.py (B15): the energy collector keeps sampling while the caller is inside
a model call. Two shapes of call: blocked on I/O (an HTTP request to the engine; the GIL is released) and busy
in Python (the GIL is held, released only at the interpreter's switch interval). In both, the sampling
thread must tick at its effective rate with no gap longer than three intervals (busy: plus 50 ms).
Uses the collector's own counters (_stats ticks, max_gap_ns, effective_hz); no DB, no hardware.
"""

import time
import unittest
from typing import Dict, Optional

from core.readers.energy_collector import EnergyCollector
from core.readers.measurement_schema import SCHEMA_SPBM_ARM
from core.readers.persistence_adapter import PersistenceAdapter


class _Adapter(PersistenceAdapter):
    def __init__(self):
        self.samples = []

    def write(self, sample) -> None:
        self.samples.append(sample)

    def flush(self) -> None:
        pass


class _CountingReader:
    """Counters rise with wall time, as a real package counter does during a call."""

    def __init__(self):
        self._t0 = time.monotonic()

    def get_measurement_schema(self):
        return SCHEMA_SPBM_ARM

    def read_energy(self) -> Dict[str, Optional[int]]:
        e = int((time.monotonic() - self._t0) * 1e6)          # 1 W equivalent
        return {"pkg": e * 30, "cpu_p": e * 10, "cpu_e": e * 2, "gpu": e * 15}

    def is_available(self) -> bool:
        return True

    def get_name(self) -> str:
        return "CountingReader"


def _run(call, seconds):
    adapter = _Adapter()
    col = EnergyCollector(_CountingReader(), [adapter], run_id=1, source_id=1)
    col.start()
    t0 = time.monotonic()
    call(seconds)
    held = time.monotonic() - t0
    col.stop()
    return col._stats, adapter, held


def _blocked_on_io(seconds):
    time.sleep(seconds)                     # stands for the socket wait of an engine request


def _busy_in_python(seconds):
    end = time.monotonic() + seconds
    x = 0
    while time.monotonic() < end:           # holds the GIL between switch intervals
        x += 1


class TestB15(unittest.TestCase):
    def _check(self, stats, adapter, held, slack_s):
        hz = stats["effective_hz"]
        interval_s = 1.0 / hz
        expected = held * hz
        self.assertGreaterEqual(stats["ticks"], int(0.7 * expected),
                                "only %d ticks in %.2f s at %.1f Hz" % (stats["ticks"], held, hz))
        self.assertLessEqual(stats["max_gap_ns"] / 1e9, 3 * interval_s + slack_s,
                             "gap %.3f s at %.1f Hz" % (stats["max_gap_ns"] / 1e9, hz))
        self.assertGreater(len(adapter.samples), 0)
        self.assertEqual(stats["errors"], 0)

    def test_sampling_while_blocked_on_io(self):
        stats, adapter, held = _run(_blocked_on_io, 1.5)
        self._check(stats, adapter, held, 0.0)

    def test_sampling_while_busy_in_python(self):
        stats, adapter, held = _run(_busy_in_python, 1.5)
        self._check(stats, adapter, held, 0.05)


if __name__ == "__main__":
    unittest.main()
