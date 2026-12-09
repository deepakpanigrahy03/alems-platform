"""The plan loader passes the gap-recording key; integrity no longer fails on in-run samples."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def test_plan_loader_passes_gap_keys_only_when_set():
    src = _src("core/sequencer/plan.py")
    assert '"record_between_sessions": bool(seq["record_between_sessions"])' in src
    assert 'if "record_between_sessions" in seq else {}' in src


def test_gap_recorder_reads_the_loaded_key():
    assert 'get("record_between_sessions")' in _src("core/sequencer/gap_recording.py")


def test_integrity_does_not_fail_on_samples_inside_runs():
    assert "samples inside runs\"))" not in _src("scripts/test_exp_integrity.py")
