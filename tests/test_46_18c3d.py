"""tests/test_46_18c3d.py: snapshot source label, v2 strict rules and v1 lenient, v150 cause classes, v2 tasks."""
import json
import os
import sqlite3
import tempfile
import unittest

import yaml

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class TestC3d(unittest.TestCase):
    def test_source_label(self):
        from core.execution.tools import stub_server as st
        old = os.environ.pop("ALEMS_STUB_SNAPSHOT", None)
        try:
            self.assertEqual(st._source_label("live_experiments_db"), {"source": "live_experiments_db"})
            p = os.path.join(tempfile.mkdtemp(), "s.db")
            open(p, "wb").write(b"x")
            os.environ["ALEMS_STUB_SNAPSHOT"] = p
            lab = st._source_label("live_experiments_db")
            self.assertEqual(lab["source"], "snapshot")
            self.assertEqual(len(lab["snapshot_sha256"]), 64)
        finally:
            os.environ.pop("ALEMS_STUB_SNAPSHOT", None)
            if old is not None:
                os.environ["ALEMS_STUB_SNAPSHOT"] = old

    def test_rules_modes(self):
        r = json.load(open(os.path.join(ROOT, "config", "rescore_rules.json")))
        self.assertEqual(r["db_query_analysis"]["mode"], "lenient")
        self.assertEqual(r["comparative_performance"]["mode"], "lenient")
        for k in ("db_query_analysis_v2", "comparative_performance_v2"):
            self.assertEqual(r[k]["mode"], "strict")
            self.assertTrue(all(len(c.get("sets", [1])) == 1 for c in r[k]["canonical"]))

    def test_v2_tasks(self):
        tasks = yaml.safe_load(open(os.path.join(ROOT, "config", "tasks.yaml")))
        items = tasks["tasks"] if isinstance(tasks, dict) and "tasks" in tasks else tasks
        flat = [t for t in (items if isinstance(items, list) else []) if isinstance(t, dict)]
        if not flat:   # the catalogue may group tasks in sections
            flat = [t for v in tasks.values() if isinstance(v, list) for t in v if isinstance(t, dict)]
        ids = {t.get("id"): t for t in flat}
        for k in ("db_query_analysis_v2", "comparative_performance_v2"):
            self.assertEqual(ids[k]["task_version"], 2)
        self.assertIn("db_query_analysis", ids)          # v1 kept unchanged

    def test_cause_view(self):
        from core.database.schema import CREATE_V_TOOL_FAILURE_CAUSE
        c = sqlite3.connect(":memory:")
        c.execute("CREATE TABLE orchestration_events (event_id INTEGER, run_id INTEGER, event_type TEXT, "
                  "tool_name TEXT, tool_success INTEGER, tool_args_json TEXT)")
        for i, t, a in [(1, "file_processor", '{"file": "x", "operation": "read"}'), (2, "database_query", "{}"),
                        (3, "database_query", '{"query": "SELEC"}'), (4, "api_query", '{"endpoint": "/m"}'),
                        (5, "api_query", None)]:
            c.execute("INSERT INTO orchestration_events VALUES (?, 1, 'tool_call', ?, 0, ?)", (i, t, a))
        c.execute(CREATE_V_TOOL_FAILURE_CAUSE)
        self.assertEqual([r[0] for r in c.execute("SELECT cause FROM v_tool_failure_cause ORDER BY event_id")],
                         ["wrong_argument_name", "empty_arguments", "invalid_sql", "stub_unreachable", "not_recorded"])


if __name__ == "__main__":
    unittest.main()
