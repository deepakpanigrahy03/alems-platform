"""Sequence gap recording: opens after a step when nothing records, closes before a profile step and at the end."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.sequencer.gap_recording import GAP_PROFILE, GapRecorder  # noqa: E402


class FakeRec:
    def __init__(self, log):
        self.log, self.session_id, self.plan = log, len(log), None

    def record_plan(self, profile_id, sha, plugin, params):
        self.plan = profile_id

    def close_and_cleanup(self):
        self.log.append(("close", self.session_id))


def _gap(on=True):
    log, active = [], {"rec": None}

    def opener(settings):
        r = FakeRec(log)
        log.append(("open", r.session_id))
        return r
    return GapRecorder({"record_between_sessions": on}, 7, opener=opener, active=lambda: active["rec"]), log, active


def test_off_by_default_changes_nothing():
    g, log, _ = _gap(on=False)
    g.after_step()
    assert log == [] and g.rec is None


def test_chain_of_two_sessions_is_covered_between_them():
    g, log, active = _gap()
    steps = [{"kind": "idle"}, {"kind": "profile"}, {"kind": "idle"}, {"kind": "profile"}, {"kind": "idle"}]
    for s in steps:
        g.before_step(s)
        if s["kind"] == "profile":
            assert g.rec is None, "two recorders would run at once"
        g.after_step()
    g.close()
    opens = [e for e in log if e[0] == "open"]
    closes = [e for e in log if e[0] == "close"]
    assert len(opens) == 3 and len(closes) == 3           # after idle, after each profile; all closed
    assert g.rec is None


def test_no_gap_while_a_session_recording_is_open():
    g, log, active = _gap()
    active["rec"] = object()                               # a session's own recording is active
    g.after_step()
    assert log == []


def test_gap_recording_is_labelled_sequence_gap():
    g, log, _ = _gap()
    g.after_step()
    assert g.rec.plan == GAP_PROFILE
    g.close()


def test_open_failure_never_stops_the_sequence():
    def bad(settings):
        raise RuntimeError("store busy")
    g = GapRecorder({"record_between_sessions": True}, 1, opener=bad, active=lambda: None)
    g.after_step()
    assert g.rec is None
