"""idle_check: GPU utilization that cannot be measured is recorded as None and never fails the check."""
import subprocess
from types import SimpleNamespace

from core.execution import scheduled_runner as sr

ISO = {"retries": 0, "idle_window_s": 0, "retry_wait_s": 0,
       "cpu_busy_max_pct": 10, "gpu_util_max_pct": 10, "gpu_check": True}


def _idle_cpu(monkeypatch):
    seq = iter([(100, 50), (200, 150)])          # busy = 0 percent
    monkeypatch.setattr(sr, "_cpu_times", lambda src: next(seq))
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)


def test_no_nvidia_smi_records_none(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("nvidia-smi")
    monkeypatch.setattr(sr.subprocess, "run", boom)
    assert sr._gpu_util() is None
    _idle_cpu(monkeypatch)
    rec = sr.idle_check(ISO)
    assert rec["ok"] is True and rec["gpu_util_pct"] is None


def test_empty_reading_records_none(monkeypatch):
    monkeypatch.setattr(sr.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert sr._gpu_util() is None
    _idle_cpu(monkeypatch)
    assert sr.idle_check(ISO)["ok"] is True


def test_failing_call_and_timeout_record_none(monkeypatch):
    monkeypatch.setattr(sr.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=9, stdout="", stderr="err"))
    assert sr._gpu_util() is None

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("nvidia-smi", 10)
    monkeypatch.setattr(sr.subprocess, "run", slow)
    assert sr._gpu_util() is None


def test_busy_gpu_still_fails(monkeypatch):
    monkeypatch.setattr(sr.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout="3\n55\n", stderr=""))
    assert sr._gpu_util() == 55.0
    _idle_cpu(monkeypatch)
    rec = sr.idle_check(ISO)
    assert rec["ok"] is False and rec["gpu_util_pct"] == 55.0
