"""
Test: llama-server per response timings reach the adapter's phase metrics (engine neutral names).

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

import inspect

from core.execution.adapters import openai_compat


def test_timings_mapped_in_call():
    src = inspect.getsource(openai_compat)
    for key in ("cache_n", "prompt_n", "prompt_ms", "predicted_ms", "predicted_per_second"):
        assert '"%s"' % key in src
    assert 'chunk.get("timings")' in src


def test_insert_names_new_columns():
    from core.database import sqlite_adapter
    src = inspect.getsource(sqlite_adapter)
    for col in ("prompt_cached_tokens", "prompt_eval_tokens", "prompt_eval_ms", "decode_ms",
                "decode_tok_s", "engine_timings_json"):
        assert col in src
