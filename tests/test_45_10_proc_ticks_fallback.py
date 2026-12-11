"""45.10 bug 2: process ticks fall back to psutil when /proc is absent (macOS)."""
import sys
import types

import core.readers.scheduler_monitor as mod

CLS = next(v for v in vars(mod).values()
           if isinstance(v, type) and "_read_proc_times" in vars(v))


def _no_proc(monkeypatch):
    real = open

    def fake(path, *a, **k):
        if str(path).startswith("/proc/"):
            raise FileNotFoundError(path)
        return real(path, *a, **k)
    monkeypatch.setattr("builtins.open", fake)


def test_psutil_fallback(monkeypatch):
    _no_proc(monkeypatch)
    times = types.SimpleNamespace(user=1.5, system=0.25)
    fake = types.SimpleNamespace(Process=lambda pid: types.SimpleNamespace(cpu_times=lambda: times))
    monkeypatch.setitem(sys.modules, "psutil", fake)
    self = CLS.__new__(CLS)
    assert CLS._read_proc_times(self, 123) == (175, 25)
    assert CLS._read_proc_ticks(self, 123) == 175


def test_unknown_stays_null(monkeypatch):
    _no_proc(monkeypatch)
    monkeypatch.setitem(sys.modules, "psutil", None)  # import fails
    self = CLS.__new__(CLS)
    assert CLS._read_proc_times(self, 123) == (None, None)
    assert CLS._read_proc_ticks(self, 0) is None
