"""tests/test_46_18c2d.py: verified fields at goal end; plugin annotations on the runner path."""
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest

from core.execution import pending_annotations as pa

OUT = {"completed": 0, "verified_correct": 0, "infra_failure": 0, "verifier_failure": 0, "version": "v1",
       "evidence": None, "how": "not_completed"}


def _store():
    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE goal_execution (goal_id INTEGER, task_id TEXT, winning_run_id INTEGER, workflow_type TEXT);"
        "CREATE TABLE goal_attempt (attempt_id INTEGER, goal_id INTEGER, attempt_number INTEGER, is_winning INTEGER,"
        " completed INTEGER, verified_correct INTEGER, infra_failure INTEGER, verifier_failure INTEGER,"
        " verifier_version TEXT, verifier_evidence TEXT);"
        "CREATE TABLE span_annotations (annotation_id INTEGER PRIMARY KEY, span_id TEXT, annotation_type TEXT,"
        " annotation_version TEXT, source TEXT, payload TEXT, provenance_ref TEXT);"
        "INSERT INTO goal_execution VALUES (1, 'code_sorting', NULL, 'agentic'), (2, 'code_sorting', 9, 'linear'),"
        " (3, 'bfcl_x', 9, 'linear');"
        "INSERT INTO goal_attempt (attempt_id, goal_id, attempt_number, is_winning) VALUES (10, 1, 1, 0), (11, 1, 2, 0),"
        " (12, 3, 1, 1);")
    return c


class TestFillGoal(unittest.TestCase):
    def test_last_attempt_when_none_won(self):
        from core.attribution import live_verify as lv
        cr = types.ModuleType("core.cli.cmd_rescore"); cr._verify = lambda con, g, rule: dict(OUT, g=g)
        rs = types.ModuleType("core.attribution.rescore"); rs.rule_for = lambda t, rules: rules.get(t)
        sys.modules["core.cli.cmd_rescore"], sys.modules["core.attribution.rescore"] = cr, rs
        p = os.path.join(tempfile.mkdtemp(), "r.json")
        json.dump({"code_sorting": {"type": "code_exec"}, "bfcl_x": {"type": "bfcl_state"}}, open(p, "w"))
        c = _store()
        try:
            self.assertEqual(lv.fill_goal(c, 1, p), 1)
            self.assertEqual(c.execute("SELECT attempt_id FROM goal_attempt WHERE completed = 0").fetchall(), [(11,)])
            self.assertEqual(lv.fill_goal(c, 99, p), 0)
            self.assertEqual(lv.fill_goal(c, 3, p), 0)                  # linear BFCL: not applicable
        finally:
            sys.modules.pop("core.cli.cmd_rescore"); sys.modules.pop("core.attribution.rescore")


class TestWriter(unittest.TestCase):
    def test_fills_only_null(self):
        from core.database.verified_store import update_outcome
        c = _store()
        o = dict(OUT, completed=1, verified_correct=1, verifier_evidence='{"cases": 6}', verifier_version="v1")
        self.assertEqual(update_outcome(c, 10, o), 1)
        self.assertEqual(update_outcome(c, 10, dict(o, verified_correct=0)), 0)
        self.assertEqual(c.execute("SELECT verified_correct, verifier_evidence FROM goal_attempt WHERE attempt_id=10")
                         .fetchone(), (1, '{"cases": 6}'))


class TestPendingAnnotations(unittest.TestCase):
    def test_agentic_goal_gets_annotations_once(self):
        c = _store()
        pa.stash([{"annotation_type": "raf.scorer_output", "source": "p", "payload": {"a": 1}}])
        self.assertEqual(pa.flush_for_attempt(c, 2, "s2"), 0)          # linear goal: kept for the agentic one
        self.assertEqual(pa.flush_for_attempt(c, 1, "s1"), 1)
        self.assertEqual(pa.flush_for_attempt(c, 1, "s1"), 0)          # taken once
        self.assertEqual(c.execute("SELECT span_id, payload FROM span_annotations").fetchall(), [("s1", '{"a": 1}')])

    def test_clear(self):
        pa.stash([{"x": 1}]); pa.clear()
        self.assertIsNone(pa.take())


if __name__ == "__main__":
    unittest.main()
