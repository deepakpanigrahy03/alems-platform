"""tests/test_46_18c3b.py: canonical values recomputed on the frozen inputs (46.18b section 3)."""
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest

from core.attribution import fixture_verifiers as fv

FV = "f" * 64
G = {"winning_run_id": 7, "workflow_type": "agentic"}


def _env():
    d = tempfile.mkdtemp()
    snap = os.path.join(d, "snap.db")
    s = sqlite3.connect(snap)
    s.executescript("CREATE TABLE runs (run_id INTEGER, workflow_type TEXT, pkg_energy_uj REAL);"
                    "INSERT INTO runs VALUES (1, 'linear', 100.0), (2, 'linear', 300.0), (3, 'agentic', 900.0);")
    s.commit(); s.close()
    y = os.path.join(d, "b.yaml")
    open(y, "w").write("fixture_version: %s\nsnapshot:\n  path: %s\n" % (FV, snap))
    stub = types.ModuleType("core.execution.tools.stub_server")
    stub._get_metrics = lambda: {"run_count": 3, "avg_pkg_energy_uj": 433.33, "max_pkg_energy_uj": 900.0}
    stub._get_energy_summary = lambda: {"breakdown": [{"workflow_type": "agentic", "goals": 17}]}
    stub._query_experiments = lambda q: [{"task_name": "energy_trend_analysis", "provider": "vllm_local"}]
    sys.modules["core.execution.tools.stub_server"] = stub
    return y


def _store(calls, answer):
    c = sqlite3.connect(":memory:")
    c.executescript("CREATE TABLE orchestration_events (run_id INTEGER, event_type TEXT, start_time_ns INTEGER, "
                    "tool_name TEXT, tool_success INTEGER, tool_args_json TEXT, tool_result_json TEXT, fixture_version TEXT);"
                    "CREATE TABLE llm_interactions (interaction_id INTEGER, run_id INTEGER, response TEXT);")
    for i, (tool, args) in enumerate(calls):
        c.execute("INSERT INTO orchestration_events VALUES (7, 'tool_call', ?, ?, 1, ?, '\"stale reply 1\"', ?)",
                  (i, tool, json.dumps(args), FV))
    c.execute("INSERT INTO llm_interactions VALUES (1, 7, ?)", (answer,))
    return c


class TestCanonical(unittest.TestCase):
    def setUp(self):
        self.y = _env()

    def tearDown(self):
        sys.modules.pop("core.execution.tools.stub_server", None)

    def test_metrics_recomputed_not_reply(self):
        rule = {"type": "fixture_check", "required": ["api_query"],
                "canonical": [{"source": "stub:/metrics", "keys": ["run_count", "avg_pkg_energy_uj", "max_pkg_energy_uj"]}]}
        calls = [("api_query", {"endpoint": "/metrics"})]
        self.assertEqual(fv.verify(_store(calls, "3 runs, avg 433.3 uJ, max 900"), G, rule, self.y)["verified_correct"], 1)
        self.assertEqual(fv.verify(_store(calls, "1 run"), G, rule, self.y)["verified_correct"], 0)

    def test_db_sql_sets_and_terms(self):
        rule = {"type": "fixture_check", "required": ["database_query"], "min_calls": {"database_query": 2},
                "canonical": [{"source": "db:sql", "sets": [
                    {"name": "avg", "sql": "SELECT workflow_type, AVG(pkg_energy_uj) FROM runs GROUP BY workflow_type"}]}]}
        two = [("database_query", {"query": "SELECT 1"}), ("database_query", {"query": "SELECT 2"})]
        self.assertEqual(fv.verify(_store(two, "agentic 900, linear 200"), G, rule, self.y)["verified_correct"], 1)
        self.assertEqual(fv.verify(_store(two, "agentic 900 only"), G, rule, self.y)["verified_correct"], 0)
        self.assertEqual(fv.verify(_store(two[:1], "agentic 900, linear 200"), G, rule, self.y)["verified_correct"], 0)

    def test_db_stored_rows_in_file_and_order(self):
        rule = {"type": "fixture_check", "order": ["database_query", "file_processor"], "files": ["out.txt"],
                "canonical": [{"source": "db:stored", "kind": "rows", "min": 10, "in": "file:out.txt"}]}
        q = ("database_query", {"query": "SELECT run_id, pkg_energy_uj FROM runs"})
        w = ("file_processor", {"operation": "write", "filename": "out.txt", "content": "100.0\n300.0\n900.0"})
        self.assertEqual(fv.verify(_store([q, w], "done"), G, rule, self.y)["verified_correct"], 1)
        self.assertEqual(fv.verify(_store([w, q], "done"), G, rule, self.y)["verified_correct"], 0)   # wrong order

    def test_file_values_absent(self):
        rule = {"type": "fixture_check", "required": ["file_processor"], "files": ["p.txt"],
                "file_values": {"file": "p.txt", "values": [312.4, 198.7], "absent": [412, 38.5]}}
        ok = ("file_processor", {"operation": "write", "filename": "p.txt", "content": "pkg 312.4 J, gpu 198.7 J"})
        extra = ("file_processor", {"operation": "write", "filename": "p.txt", "content": "pkg 312.4 J, gpu 198.7 J, ttft 412 ms"})
        self.assertEqual(fv.verify(_store([ok], "x"), G, rule, self.y)["verified_correct"], 1)
        self.assertEqual(fv.verify(_store([extra], "x"), G, rule, self.y)["verified_correct"], 0)

    def test_search_terms_and_calc(self):
        r1 = {"type": "fixture_check", "required": ["web_search"],
              "canonical": [{"source": "stub:/search", "kind": "terms", "min": 2}]}
        s = [("web_search", {"query": "energy"})]
        self.assertEqual(fv.verify(_store(s, "energy_trend_analysis on vllm_local"), G, r1, self.y)["verified_correct"], 1)
        sys.modules["core.execution.tools.stub_server"]._query_experiments = lambda q: [
            {"title": "No results", "snippet": "No experiments match: %s" % q}]
        self.assertEqual(fv.verify(_store(s, "No results. No experiments match: energy"), G, r1, self.y)["verified_correct"], 0)
        r2 = {"type": "fixture_check", "required": ["calculator"], "canonical": [{"source": "calc:stored"}]}
        c = [("calculator", {"expression": "(100+300)/2"})]
        self.assertEqual(fv.verify(_store(c, "mean is 200"), G, r2, self.y)["verified_correct"], 1)

    def test_missing_snapshot_is_verifier_failure(self):
        y = os.path.join(tempfile.mkdtemp(), "b.yaml")
        open(y, "w").write("fixture_version: %s\nsnapshot:\n  path: /nonexistent.db\n" % FV)
        rule = {"type": "fixture_check", "canonical": [{"source": "stub:/metrics"}]}
        o = fv.verify(_store([("api_query", {"endpoint": "/metrics"})], "3"), G, rule, y)
        self.assertEqual(o["verifier_failure"], 1)


if __name__ == "__main__":
    unittest.main()
