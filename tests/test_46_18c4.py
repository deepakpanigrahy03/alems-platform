"""tests/test_46_18c4.py: tracing_off vs no_trace_span from the serve provenance command."""
import sqlite3
import unittest
from unittest import mock

from core.llm import engine_timing as et


def _conn():
    c = sqlite3.connect(":memory:")
    c.executescript("CREATE TABLE runs (run_id INTEGER, start_time_ns INTEGER);"
                    "CREATE TABLE llm_interactions (run_id INTEGER, model_name TEXT);"
                    "INSERT INTO runs VALUES (1, 100), (2, 100), (3, 100);"
                    "INSERT INTO llm_interactions VALUES (1, 'M'), (2, 'M'), (3, 'M');")
    return c


class TestReason(unittest.TestCase):
    def setUp(self):
        et._REASON_CACHE.clear()

    def tearDown(self):
        et._REASON_CACHE.clear()

    def test_cache_is_per_connection(self):
        a, b = _conn(), _conn()
        with mock.patch("core.attribution.run_context.provenance_for", return_value={"command": "vllm serve M"}):
            self.assertEqual(et._missing_span_reason(a, 1), "tracing_off")
        with mock.patch("core.attribution.run_context.provenance_for", return_value=None):
            self.assertEqual(et._missing_span_reason(b, 1), "no_trace_span")

    def test_off_on_unknown(self):
        c = _conn()
        with mock.patch("core.attribution.run_context.provenance_for",
                        return_value={"command": ["vllm", "serve", "M", "--enable-request-id-headers"]}):
            self.assertEqual(et._missing_span_reason(c, 1), "tracing_off")
        with mock.patch("core.attribution.run_context.provenance_for",
                        return_value={"command": "vllm serve M --otlp-traces-endpoint http://x"}):
            self.assertEqual(et._missing_span_reason(c, 2), "no_trace_span")
        with mock.patch("core.attribution.run_context.provenance_for", return_value=None):
            self.assertEqual(et._missing_span_reason(c, 3), "no_trace_span")


if __name__ == "__main__":
    unittest.main()
