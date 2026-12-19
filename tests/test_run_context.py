"""tests/test_run_context.py: run manifest from provenance, goal context and lead in (SPEC 46.18d)."""
import json
import os
import sqlite3
import tempfile
import unittest

from core.attribution import run_context as rc

PROV = {"created_utc": "2026-12-18T01:51:45Z", "engine": "vllm", "engine_version": "0.23.0",
        "served_model_name": "M", "settings": {"dtype": "auto"}, "command_sha256": "abc",
        "command": ["vllm", "serve", "--otlp-traces-endpoint", "x", "--collect-detailed-traces", "model"]}
T0 = rc._utc_ns("2026-12-18T01:51:45Z")


class _Db(object):
    def __init__(self, conn):
        self.conn = conn


def _store():
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE runs (run_id INTEGER PRIMARY KEY, start_time_ns INTEGER, start_temp_c REAL, engine_name TEXT,
        engine_version TEXT, model_precision TEXT, serving_config_hash TEXT, tracing_mode TEXT, stub_snapshot_sha256 TEXT);
    CREATE TABLE llm_interactions (run_id INTEGER, model_name TEXT, provider TEXT);
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, exp_id INTEGER, previous_goal_id INTEGER,
        inter_goal_pause_s REAL, pre_goal_idle_temp_c REAL);
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id INTEGER, run_id INTEGER,
        started_at_ns INTEGER, finished_at_ns INTEGER, lead_in_s REAL);
    """)
    c.executemany("INSERT INTO runs (run_id, start_time_ns, start_temp_c) VALUES (?,?,?)",
                  [(1, T0 + 10**9, 40.0), (2, T0 + 100 * 10**9, 44.5)])
    c.executemany("INSERT INTO llm_interactions VALUES (?, 'M', ?)", [(1, "vllm_local"), (2, "vllm_remote")])
    c.executemany("INSERT INTO goal_execution (goal_id, exp_id) VALUES (?, 7)", [(10,), (11,)])
    c.executemany("INSERT INTO goal_attempt VALUES (?,?,?,?,?,NULL)",
                  [(100, 10, 1, T0 + 10**9, T0 + 50 * 10**9), (101, 11, 2, T0 + 98 * 10**9, T0 + 120 * 10**9)])
    return c


class TestRunContext(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "serve_M.json"), "w") as fh:
            json.dump(PROV, fh)
        rc.PROVENANCE_GLOB = os.path.join(self.d, "serve_*.json")
        self._glob = rc.provenance_for.__defaults__
        rc.provenance_for.__defaults__ = (rc.PROVENANCE_GLOB,)

    def tearDown(self):
        rc.provenance_for.__defaults__ = self._glob

    def test_manifest(self):
        c = _store()
        rc.fill_run_context(_Db(c), 1)
        self.assertEqual(c.execute("SELECT engine_name, engine_version, model_precision, serving_config_hash, "
                                   "tracing_mode FROM runs WHERE run_id = 1").fetchone(),
                         ("vllm", "0.23.0", "auto", "abc", "otel_detailed"))

    def test_remote_provider_gets_no_manifest(self):
        c = _store()
        rc.fill_run_context(_Db(c), 2)
        self.assertIsNone(c.execute("SELECT engine_name FROM runs WHERE run_id = 2").fetchone()[0])

    def test_provenance_after_run_ignored(self):
        self.assertIsNone(rc.provenance_for("M", T0 - 1))

    def test_goal_context_and_lead_in(self):
        c = _store()
        rc.fill_run_context(_Db(c), 1)
        rc.fill_run_context(_Db(c), 2)
        self.assertEqual(c.execute("SELECT previous_goal_id, inter_goal_pause_s, pre_goal_idle_temp_c FROM goal_execution "
                                   "WHERE goal_id = 11").fetchone(), (10, 48.0, 44.5))
        self.assertEqual(c.execute("SELECT lead_in_s FROM goal_attempt WHERE attempt_id = 101").fetchone()[0], 2.0)
        self.assertIsNone(c.execute("SELECT previous_goal_id FROM goal_execution WHERE goal_id = 10").fetchone()[0])

    def test_never_raises(self):
        self.assertEqual(rc.fill_run_context(object(), 1), {})


if __name__ == "__main__":
    unittest.main()
