"""Every decider call is timed (decide_ns) in core."""
from types import SimpleNamespace

import pytest

from core.execution.scheduled_runner import _timed_decide


def test_decide_ns_in_record_and_executor():
    def decide(attempt, ex):
        ex._raf_decision_detail = {attempt: {"option": "FR_warm", "history_query_ns": 5}}
        return "FR_warm"
    ex = SimpleNamespace()
    assert _timed_decide(decide)(2, ex) == "FR_warm"
    rec = ex._raf_decision_detail[2]
    assert isinstance(rec["decide_ns"], int) and rec["decide_ns"] >= 0
    assert ex._raf_decide_ns[2] == rec["decide_ns"] and rec["history_query_ns"] == 5


def test_decider_without_record_and_raising_still_timed():
    def boom(attempt, ex):
        raise RuntimeError("x")
    ex = SimpleNamespace()
    with pytest.raises(RuntimeError):
        _timed_decide(boom)(2, ex)
    assert ex._raf_decide_ns[2] >= 0


def test_wrapper_keeps_uses_model():
    d = lambda a, e: None
    d.uses_model = True
    assert _timed_decide(d).uses_model is True
