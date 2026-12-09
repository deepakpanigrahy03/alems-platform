"""Gap recording hand-over: closes before thermal_session steps, reopens after a hand-over, label has a sha."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core.sequencer.gap_recording import GAP_PROFILE_SHA, GapRecorder  # noqa: E402


class FakeRec:
    def __init__(self):
        self._closed, self.sha = False, None

    def record_plan(self, profile_id, sha, plugin, params):
        self.sha = sha

    def close_and_cleanup(self):
        self._closed = True


def _gap():
    recs = []

    def opener(settings):
        recs.append(FakeRec())
        return recs[-1]
    return GapRecorder({"record_between_sessions": True}, 1, opener=opener, active=lambda: None), recs


def test_closes_before_a_thermal_session_step():
    g, recs = _gap()
    g.after_step()
    g.before_step({"kind": "thermal_session", "params": {"profile": "x.yaml"}})
    assert recs[0]._closed and g.rec is None


def test_reopens_after_a_hand_over_closed_elsewhere():
    g, recs = _gap()
    g.after_step()
    recs[0]._closed = True                 # open_recording of the next session closed it
    g.after_step()
    assert len(recs) == 2 and g.rec is recs[1]
    assert getattr(recs[1], "is_sequence_gap", False)


def test_label_has_a_profile_fingerprint():
    g, recs = _gap()
    g.after_step()
    assert recs[0].sha == GAP_PROFILE_SHA and len(GAP_PROFILE_SHA) == 64


def test_open_recording_hands_over_from_a_gap_recording():
    src = open(os.path.join(ROOT, "core", "recording", "session.py"), encoding="utf-8").read()
    i = src.index("def open_recording")
    body = src[i:i + 1500]
    assert "is_sequence_gap" in body and body.index("is_sequence_gap") < body.index("build_readers()")
