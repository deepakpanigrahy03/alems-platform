"""
Test: an adapter error is a failed call, never an answer (server down stored as success, runs 1462, 1463).

Author: Deepak Panigrahy
Date: 2026-12-04
Version: 1.0.0
"""

import importlib
import inspect

import pytest

ADAPTERS = ["core.execution.adapters.openai_compat", "core.execution.adapters.llama_cpp",
            "core.execution.adapters.gemini", "core.execution.adapters.anthropic"]


@pytest.mark.parametrize("modname", ADAPTERS)
def test_error_result_names_the_error(modname):
    """Every adapter's error result carries the error, so callers can tell it from an answer."""
    try:
        mod = importlib.import_module(modname)
    except ImportError as exc:                  # optional client library missing on this machine
        pytest.skip("%s not importable: %s" % (modname, exc))
    classes = [c for _, c in inspect.getmembers(mod, inspect.isclass)
               if c.__module__ == mod.__name__ and hasattr(c, "_error_result")]
    assert classes, "no adapter class with _error_result in %s" % modname
    for cls in classes:
        obj = object.__new__(cls)               # constructor needs a server config; not under test
        obj._make_phase_metrics = lambda **kw: dict(kw)
        res = cls._error_result(obj, "connection refused", 0.0)
        assert res["error"] == "connection refused"
        assert res["content"] == "Error: connection refused"
