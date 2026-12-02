"""
Test: a reader left open by a failed run is stopped when the next window starts.

Author: Deepak Panigrahy
Date: 2026-12-02
Version: 1.0.0
"""

from core.readers.traffic_collector import TrafficCollector


class _Reader:
    """Fake traffic reader that records how often it was started and stopped."""
    started = 0
    stopped = 0

    def get_name(self):
        return "fake"

    def is_available(self):
        return True

    def start(self):
        _Reader.started += 1

    def stop(self):
        _Reader.stopped += 1
        return {"reader": "fake", "status": "measured"}


def test_leftover_reader_is_stopped(monkeypatch):
    monkeypatch.setattr(TrafficCollector, "_registered", staticmethod(lambda: {"fake": _Reader}))
    _Reader.started = _Reader.stopped = 0
    c = TrafficCollector()
    c.start()                      # window of a run that then fails: stop() is never called
    c.start()                      # next run: the leftover reader must be stopped first
    assert _Reader.stopped == 1
    assert len(c.stop()) == 1      # only the new window's result is returned
    assert _Reader.started == 2 and _Reader.stopped == 2
