"""tests/test_46_18c3.py: fixture_check and grounded_check (pre_snapshot, written files, grounding, code file)."""
import json
import os
import sqlite3
import tempfile
import unittest

from core.attribution import fixture_verifiers as fv

FV = "f" * 64


def _store(calls, answer):
    c = sqlite3.connect(":memory:")
    c.executescript("CREATE TABLE orchestration_events (run_id INTEGER, event_type TEXT, start_time_ns INTEGER, "
                    "tool_name TEXT, tool_success INTEGER, tool_args_json TEXT, tool_result_json TEXT, fixture_version TEXT);"
                    "CREATE TABLE llm_interactions (interaction_id INTEGER, run_id INTEGER, response TEXT);")
    for i, (tool, ok, args, res, ver) in enumerate(calls):
        c.execute("INSERT INTO orchestration_events VALUES (7, 'tool_call', ?, ?, ?, ?, ?, ?)",
                  (i, tool, ok, json.dumps(args), json.dumps(res), ver))
    c.execute("INSERT INTO llm_interactions VALUES (1, 7, ?)", (answer,))
    return c


def _fixtures():
    p = os.path.join(tempfile.mkdtemp(), "b.yaml")
    open(p, "w").write("fixture_version: %s\n" % FV)
    return p


G = {"winning_run_id": 7, "workflow_type": "agentic"}


class TestHelpers(unittest.TestCase):
    def test_numbers_and_matches(self):
        self.assertEqual(fv.numbers("cost 1,234.5 J and 0.79 or 3e2"), [1234.5, 0.79, 300.0])
        self.assertTrue(fv.matches(79.0, 0.79))          # percent
        self.assertTrue(fv.matches(312.4, 312400000))    # uJ to J
        self.assertTrue(fv.matches(312.0, 312.4))        # stated rounding
        self.assertFalse(fv.matches(300.0, 312.4))

    def test_grounding(self):
        pool = [100.0, 40.0]
        self.assertTrue(fv.grounded(60.0, pool))         # difference
        self.assertTrue(fv.grounded(2.5, pool))          # ratio
        self.assertFalse(fv.grounded(77.0, pool))
        self.assertFalse(fv.cited(7) or fv.cited(2026))


class TestVerify(unittest.TestCase):
    def test_pre_snapshot(self):
        c = _store([("api_query", 1, {"endpoint": "/metrics"}, {"run_count": 5}, "live")], "5 runs")
        o = fv.verify(c, G, {"type": "fixture_check", "required": ["api_query"]}, _fixtures())
        self.assertEqual((o["verifier_failure"], o["how"]), (1, "pre_snapshot"))

    def test_linear_not_applicable(self):
        o = fv.verify(None, dict(G, workflow_type="linear"), {"type": "fixture_check"})
        self.assertEqual((o["completed"], o["verified_correct"], o["verifier_failure"]), (None, None, 0))

    def test_values_from(self):
        res = {"run_count": 2262, "avg_pkg_energy_uj": 312400000.0, "max_pkg_energy_uj": 912000000.0}
        rule = {"type": "fixture_check", "required": ["api_query"],
                "values_from": {"tool": "api_query", "endpoint": "/metrics", "keys": list(res)}}
        good = _store([("api_query", 1, {"endpoint": "/metrics"}, res, FV)], "2262 runs, mean 312.4 J, max 912 J")
        bad = _store([("api_query", 1, {"endpoint": "/metrics"}, res, FV)], "2262 runs, mean 300 J")
        self.assertEqual(fv.verify(good, G, rule, _fixtures())["verified_correct"], 1)
        self.assertEqual(fv.verify(bad, G, rule, _fixtures())["verified_correct"], 0)

    def test_missing_tool_fails(self):
        c = _store([("calculator", 1, {"expression": "1+1"}, 2, FV)], "2")
        o = fv.verify(c, G, {"type": "fixture_check", "required": ["api_query"]}, _fixtures())
        self.assertEqual(o["verified_correct"], 0)

    def test_tool_chain(self):
        rule = {"type": "fixture_check", "required": ["database_query", "file_processor"],
                "files": ["raw_energy.txt", "energy_summary.txt"],
                "derived_file": {"source": "raw_energy.txt", "target": "energy_summary.txt"}, "step_count": True}
        calls = [("database_query", 1, {"query": "q"}, [[120.0], [80.0]], FV),
                 ("file_processor", 1, {"operation": "write", "filename": "raw_energy.txt", "content": "120.0\n80.0"}, "ok", FV),
                 ("file_processor", 1, {"operation": "write", "filename": "energy_summary.txt", "content": "mean 100.0 total 200"}, "ok", FV)]
        self.assertEqual(fv.verify(_store(calls, "Done in 3 steps"), G, rule, _fixtures())["verified_correct"], 1)
        self.assertEqual(fv.verify(_store(calls, "Done in 4 steps"), G, rule, _fixtures())["verified_correct"], 0)

    def test_grounded_check(self):
        rule = {"type": "grounded_check", "required": ["database_query", "file_processor"]}
        db = ("database_query", 1, {"query": "q"}, [[150.5], [301.0]], FV)
        good = [db, ("file_processor", 1, {"operation": "write", "filename": "plan.md", "content": "agentic uses 2.0x (301.0 vs 150.5)"}, "ok", FV)]
        bad = [db, ("file_processor", 1, {"operation": "write", "filename": "plan.md", "content": "saves 37.2 percent"}, "ok", FV)]
        nofile = [db]
        self.assertEqual(fv.verify(_store(good, "see plan"), G, rule, _fixtures())["verified_correct"], 1)
        self.assertEqual(fv.verify(_store(bad, "see plan"), G, rule, _fixtures())["verified_correct"], 0)
        self.assertEqual(fv.verify(_store(nofile, "x"), G, rule, _fixtures())["verified_correct"], 0)

    def test_file_values(self):
        rule = {"type": "fixture_check", "required": ["file_processor"],
                "file_values": {"values": [24, 312.4, 198.7, 3.42, 21.6, 412, 38.5, 0.79, 7.9], "min": 5}}
        w = ("file_processor", 1, {"operation": "write", "filename": "s.txt",
                                   "content": "24 runs, 312.4 J pkg, 198.7 J gpu, tax 3.42x, pass 79%"}, "ok", FV)
        self.assertEqual(fv.verify(_store([w], "ok"), G, rule, _fixtures())["verified_correct"], 1)

    def test_rules_file_loads(self):
        here = os.path.dirname(os.path.abspath(__file__))
        rules = json.load(open(os.path.join(here, "..", "config", "rescore_rules.json")))
        for t in ("current_info_retrieval", "debug_with_file_check", "tool_chain_execution", "experiment_planning"):
            self.assertIn(rules[t]["type"], ("fixture_check", "grounded_check"))


if __name__ == "__main__":
    unittest.main()
