"""tests/test_verifiers.py: positive and negative controls for the 46.18b verifiers."""
import json
import sqlite3
import unittest

from core.attribution import verifiers as v

RULE = {"entry": "add_numbers",
        "cases": [[[2, 3], 5], [[-4, 1], -3], [[0, 0], 0], [[1.5, 2.25], 3.75],
                  [[10 ** 18, 1], 10 ** 18 + 1], [["ab", "cd"], "abcd"]]}


class TestOutcomeRules(unittest.TestCase):
    def test_not_completed_is_zero(self):
        self.assertEqual(v.outcome(0, 1)["verified_correct"], 0)

    def test_failures_give_null(self):
        self.assertIsNone(v.outcome(1, 1, infra=1)["verified_correct"])
        self.assertIsNone(v.outcome(1, 1, vfail=1)["verified_correct"])


class TestCodeExec(unittest.TestCase):
    def test_positive_control(self):
        o = v.verify_code("```python\ndef add_numbers(a, b):\n    return a + b\n```", RULE)
        self.assertEqual(o["verified_correct"], 1, o)
        self.assertIn(json.loads(o["verifier_evidence"])["isolation"], ("unshare_net", "proxy_off_socket_block"))

    def test_negative_controls(self):
        for bad in ("def add_numbers(a,b)\n    return a + b",                       # the unfixed bug
                    "```python\ndef add_numbers(a, b):\n    return int(a) + int(b)\n```",  # floats and strings
                    "```python\ndef add_numbers(a, b):\n    return 5\n```",           # hard coded
                    "I fixed it."):                                                  # no code
            self.assertEqual(v.verify_code(bad, RULE)["verified_correct"], 0, bad)

    def test_network_blocked(self):
        code = ("```python\nimport socket\ndef add_numbers(a, b):\n"
                "    socket.create_connection(('1.1.1.1', 53), 1)\n    return a + b\n```")
        self.assertEqual(v.verify_code(code, RULE)["verified_correct"], 0)

    def test_runaway_limited(self):
        code = "```python\ndef add_numbers(a, b):\n    while True:\n        pass\n```"
        self.assertEqual(v.verify_code(code, dict(RULE, timeout_s=3, cpu_s=2))["verified_correct"], 0)


class _Scorer(object):
    def score(self, actual, expected):
        d = json.loads(actual)
        return (1.0 if d["turns"] == [["ok()"]] else 0.0), 1.0, "fixture"


class TestBfcl(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE span_annotations (span_id TEXT, annotation_type TEXT, payload TEXT)")

    def _put(self, span, turns):
        p = {"scorer_output": json.dumps({"task_id": "bfcl_multi_turn_base_1", "turns": turns})}
        self.con.execute("INSERT INTO span_annotations VALUES (?, 'raf.scorer_output', ?)", (span, json.dumps(p)))

    def test_positive_and_negative(self):
        self._put("s1", [["ok()"]]); self._put("s2", [["wrong()"]])
        ok = v.verify_bfcl(self.con, {"span_id": "s1", "completed": 1}, "bfcl_multi_turn_base_1", _Scorer())
        bad = v.verify_bfcl(self.con, {"span_id": "s2", "completed": 1}, "bfcl_multi_turn_base_1", _Scorer())
        self.assertEqual((ok["verified_correct"], bad["verified_correct"]), (1, 0))

    def test_missing_input_is_verifier_failure(self):
        o = v.verify_bfcl(self.con, {"span_id": "none", "completed": 1}, "bfcl_multi_turn_base_1", _Scorer())
        self.assertEqual((o["verifier_failure"], o["verified_correct"]), (1, None))


class TestCapture(unittest.TestCase):
    def test_trunc(self):
        self.assertEqual(json.loads(v.trunc_json({"a": 1})), {"a": 1})
        big = json.loads(v.trunc_json("x" * 10000))
        self.assertTrue(big["truncated"])
        self.assertIsNone(v.trunc_json(None))


class _Ext(object):
    def __init__(self):
        self.calls = []

    def persist(self, conn, attempt_id, goal_id, computation):
        self.calls.append((attempt_id, goal_id, computation))
        return 7


class TestQualityRow(unittest.TestCase):
    def test_verdict_row(self):
        o = v.outcome(1, 1, how="code_exec")
        ext = _Ext()
        qid = v.persist_quality(None, {"_outcome": o, "_rule": RULE and dict(RULE, type="code_exec"),
                                       "attempt_id": 3, "goal_id": 4, "task_id": "bug_fixing"}, ext)
        comp = ext.calls[0][2]
        self.assertEqual((qid, comp.judge_method, comp.result.score_method, comp.result.pass_fail, comp.metric_type),
                         (7, "code_exec", "back_scored", 1, "binary"))

    def test_verifier_failure_row(self):
        o = v.outcome(1, None, vfail=1, how="no_scorer_output_stored")
        ext = _Ext()
        v.persist_quality(None, {"_outcome": o, "_rule": {"type": "bfcl_state"}, "attempt_id": 3, "goal_id": 4,
                                 "task_id": "bfcl_multi_turn_base_1"}, ext)
        comp = ext.calls[0][2]
        self.assertEqual((comp.result.score_method, comp.result.pass_fail, comp.per_judge), ("needs_review", None, []))


if __name__ == "__main__":
    unittest.main()
