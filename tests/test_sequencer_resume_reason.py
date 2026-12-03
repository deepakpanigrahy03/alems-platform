"""Sequencer resume writes the stop facts passed in ALEMS_RESUME_REASON on the attempt it closes."""
import json

from core.sequencer.runner import Sequencer


class FakeStore(object):
    def __init__(self):
        self.closed = []

    def check_schema(self):
        pass

    def running_attempts(self, sid):
        return [41]

    def finish_attempt(self, aid, status, outcome, extra_fn=None):
        self.closed.append((aid, status, outcome))

    def pending_steps(self, sid):
        return []


def _seq():
    s = Sequencer.__new__(Sequencer)
    s.store = FakeStore()
    s._dispatch = lambda sid, plan, steps: 0
    return s


def test_default_reason_unchanged(monkeypatch):
    monkeypatch.delenv("ALEMS_RESUME_REASON", raising=False)
    s = _seq()
    s.resume(9, {})
    assert s.store.closed == [(41, "interrupted", {"reason_code": "resumed",
                                                   "reason_detail": "worker ended before completion was recorded"})]


def test_thermal_stop_reason_written(monkeypatch):
    detail = json.dumps({"temperature_c": 92.4, "sensor": "acpi_z0_pkg_max", "resume_no": 1})
    monkeypatch.setenv("ALEMS_RESUME_REASON", json.dumps({"reason_code": "thermal_stop", "reason_detail": detail}))
    s = _seq()
    s.resume(9, {})
    aid, status, outcome = s.store.closed[0]
    assert status == "interrupted" and outcome["reason_code"] == "thermal_stop" and outcome["reason_detail"] == detail


def test_bad_reason_falls_back(monkeypatch):
    monkeypatch.setenv("ALEMS_RESUME_REASON", "not json")
    s = _seq()
    s.resume(9, {})
    assert s.store.closed[0][2]["reason_code"] == "resumed"
