"""tests/test_engine_timing.py: SPEC 46.17 collector tests (no engine, no store needed)."""

import json
import os
import sqlite3
import tempfile
import unittest

from core.llm import engine_timing as et

S = 1_000_000_000
RID = "0123456789abcdef0123456789abcdef"


def _span(start=10 * S, end=12 * S, q=0.1, ttft=0.5, pf=0.3, dc=1.2, rid="chatcmpl-" + RID):
    return {"start_ns": start, "end_ns": end, "attrs": {
        "gen_ai.request.id": rid, "gen_ai.latency.time_in_queue": q,
        "gen_ai.latency.time_to_first_token": ttft,
        "gen_ai.latency.time_in_model_prefill": pf, "gen_ai.latency.time_in_model_decode": dc}}


CFG = {"engines": {"vllm": {"match": ["vllm"], "source": "otel"},
                   "llama_cpp": {"match": ["llama"], "source": "response"},
                   "sglang": {"match": ["sglang"], "source": "unavailable", "reason": "x"}},
       "default": {"source": "unavailable", "reason": "remote_api_no_engine_timing"},
       "otel": {"same_host_uncertainty_ns": 1000000, "clock_tolerance_ns": 5000000}}


class TestInsertFields(unittest.TestCase):
    def setUp(self):
        et._RECEIVER_STATE.clear()
        et._RECEIVER_STATE["http://127.0.0.1:4318/v1/traces"] = True  # receiver assumed up

    def test_receiver_down(self):
        et._RECEIVER_STATE["http://127.0.0.1:4318/v1/traces"] = False
        f = et.insert_fields("vllm", RID, cfg=CFG)
        self.assertEqual((f["engine_timing_source"], f["engine_timing_null_reason"]),
                         ("unavailable", "receiver_not_running"))

    def test_vllm_pending(self):
        f = et.insert_fields("vllm", RID, cfg=CFG)
        self.assertEqual(f["engine_timing_source"], "pending")

    def test_vllm_without_rid(self):
        f = et.insert_fields("vllm", None, cfg=CFG)
        self.assertEqual(f["engine_timing_null_reason"], "no_request_id")

    def test_llama_response(self):
        self.assertEqual(et.insert_fields("llama_cpp", RID, have_response_timings=True, cfg=CFG)
                         ["engine_timing_source"], "response")
        self.assertEqual(et.insert_fields("llama_cpp", RID, cfg=CFG)["engine_timing_null_reason"],
                         "response_without_timings")

    def test_remote_unavailable(self):
        f = et.insert_fields("groq", RID, cfg=CFG)
        self.assertEqual((f["engine_timing_source"], f["engine_timing_null_reason"]),
                         ("unavailable", "remote_api_no_engine_timing"))


class TestParsers(unittest.TestCase):
    def test_cached_tokens(self):
        self.assertEqual(et.cached_tokens_from_usage({"prompt_tokens_details": {"cached_tokens": 64}}), 64)
        self.assertIsNone(et.cached_tokens_from_usage({"prompt_tokens": 9}))  # unknown, not 0
        self.assertIsNone(et.cached_tokens_from_usage(None))

    def test_ollama(self):
        f = et.ollama_fields({"prompt_eval_duration": 2_000_000, "eval_duration": 1_000_000_000,
                              "eval_count": 50, "prompt_eval_count": 7})
        self.assertAlmostEqual(f["prompt_eval_ms"], 2.0)
        self.assertAlmostEqual(f["decode_tok_s"], 50.0)


class TestVllmSpan(unittest.TestCase):
    def test_boundaries(self):
        f, ph = et.vllm_span_fields(_span(), 10 * S - 1000, 10 * S + 600_000_000, 1000000, 5000000)
        self.assertEqual(f["engine_first_scheduled_ns"], 10 * S + 100_000_000)
        self.assertAlmostEqual(f["prompt_eval_ms"], 400.0)
        self.assertAlmostEqual(f["decode_ms"], 1500.0)
        self.assertEqual([p["phase"] for p in ph], ["queue", "prefill", "decode"])
        self.assertIsNone(f["engine_preemption_count"])

    def test_clock_check_fails(self):
        # client first token before engine first token beyond tolerance
        f, ph = et.vllm_span_fields(_span(), 10 * S, 10 * S + 100_000_000, 1000000, 5000000)
        self.assertEqual(ph, [])
        self.assertIn("clock_check_failed", f["engine_timing_null_reason"])

    def test_missing_attrs(self):
        sp = _span(); del sp["attrs"]["gen_ai.latency.time_in_queue"]
        f, ph = et.vllm_span_fields(sp, None, None, 1, 1)
        self.assertEqual(ph, [])
        self.assertIn("span_missing_fields", f["engine_timing_null_reason"])


class _Writer(object):
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)


class TestFillRun(unittest.TestCase):
    def test_join_by_request_id(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "spans_20261217.jsonl"), "w") as fh:
            fh.write(json.dumps(_span()) + "\nnot json\n")
        conn = sqlite3.connect(":memory:")
        here = os.path.dirname(os.path.abspath(__file__))
        mig = os.path.join(here, "..", "migrations", "schema", "v144_engine_timing.sql")
        conn.execute("CREATE TABLE runs (run_id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE schema_version (version INTEGER, applied_at TEXT, description TEXT)")
        conn.execute("CREATE TABLE llm_interactions (interaction_id INTEGER PRIMARY KEY, run_id INTEGER, "
                     "request_start_ns INTEGER, first_token_time_ns INTEGER, prompt_eval_ms REAL, "
                     "decode_ms REAL, engine_timings_json TEXT)")
        conn.executescript(open(mig).read())
        conn.execute("INSERT INTO runs VALUES (1)")
        conn.execute("INSERT INTO llm_interactions (interaction_id, run_id, request_start_ns, first_token_time_ns, "
                     "engine_request_id, engine_timing_source) VALUES (1, 1, ?, ?, ?, 'pending')",
                     (10 * S - 1000, 10 * S + 600_000_000, RID))
        conn.execute("INSERT INTO llm_interactions (interaction_id, run_id, engine_request_id, "
                     "engine_timing_source) VALUES (2, 1, 'ffffffffffffffffffffffffffffffff', 'pending')")
        cfg = dict(CFG); cfg["otel"] = dict(CFG["otel"], spool_dir=d)
        c = et.fill_run(conn, _Writer(conn), 1, cfg)
        self.assertEqual(c, {"pending": 2, "filled": 1, "missing": 1})
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM engine_phase_spans").fetchone()[0], 3)
        r = conn.execute("SELECT engine_timing_source, engine_timing_null_reason FROM llm_interactions "
                         "WHERE interaction_id = 2").fetchone()
        self.assertEqual(r, ("unavailable", "no_trace_span"))
        et.fill_run(conn, _Writer(conn), 1, cfg)  # idempotent rerun on the missing row only
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM engine_phase_spans").fetchone()[0], 3)


class TestWiring(unittest.TestCase):
    def test_interaction_keys(self):
        k = et.interaction_keys({"prompt_cached_tokens": 5, "other": 1})
        self.assertEqual(k["prompt_cached_tokens"], 5)
        self.assertIsNone(k["engine_request_id"])
        self.assertNotIn("other", k)

    def test_manager_layer(self):
        class Adapter(object):
            conn = sqlite3.connect(":memory:")

        class Manager(object):
            db = Adapter()
        et._DONE.discard(99)
        conn = Manager.db.conn
        conn.execute("CREATE TABLE llm_interactions (interaction_id INTEGER, run_id INTEGER, engine_request_id TEXT, "
                     "request_start_ns INTEGER, first_token_time_ns INTEGER, engine_timing_source TEXT, "
                     "engine_timing_null_reason TEXT)")
        self.assertEqual(et.fill_run_with_db(Manager(), 99), {"pending": 0, "filled": 0, "missing": 0})


if __name__ == "__main__":
    unittest.main()
