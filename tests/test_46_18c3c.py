"""tests/test_46_18c3c.py: finish_reason carried end to end; insert columns and placeholders agree."""
import os
import re
import unittest

from core.llm.engine_timing import INTERACTION_KEYS, interaction_keys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")


class TestFinishReason(unittest.TestCase):
    def test_key_copied_and_null_when_absent(self):
        self.assertIn("finish_reason", INTERACTION_KEYS)
        self.assertEqual(interaction_keys({"finish_reason": "length"})["finish_reason"], "length")
        self.assertIsNone(interaction_keys({})["finish_reason"])

    def test_insert_columns_match_placeholders(self):
        src = open(os.path.join(ROOT, "core", "database", "sqlite_adapter.py")).read()
        body = src[src.index("def insert_llm_interaction"):]
        sql = body[body.index("INSERT INTO llm_interactions"):body.index('"""', body.index("INSERT INTO llm_interactions"))]
        cols = [c.strip() for c in sql[sql.index("(") + 1:sql.index(") VALUES")].split(",") if c.strip()]
        qs = sql[sql.index("VALUES"):].count("?")
        self.assertIn("finish_reason", cols)
        self.assertEqual(len(cols), qs)

    def test_stream_no_hardcoded_stop(self):
        src = open(os.path.join(ROOT, "core", "execution", "adapters", "openai_compat.py")).read()
        self.assertNotRegex(src, r'"finish_reason":\s*"stop"')

    def test_plugin_reason(self):
        src = open(os.path.join(ROOT, "alems-plugin-bfcl", "alems_plugin_bfcl", "react.py")).read()
        self.assertIn('"ttft_null_reason": "tool_call_path_not_streamed"', src)


if __name__ == "__main__":
    unittest.main()
