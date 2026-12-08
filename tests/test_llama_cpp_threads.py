"""llama_cpp adapter passes CPU thread counts only when the model settings name them."""
import sys
import types

import pytest


class _FakeLlama:
    last_kwargs = None

    def __init__(self, **kwargs):
        _FakeLlama.last_kwargs = kwargs


@pytest.fixture
def fake_llama(monkeypatch):
    module = types.ModuleType("llama_cpp")
    module.Llama = _FakeLlama
    monkeypatch.setitem(sys.modules, "llama_cpp", module)
    _FakeLlama.last_kwargs = None
    return _FakeLlama


def _load(model_config):
    from core.execution.adapters import llama_cpp as adapter_module

    adapter = adapter_module.__dict__
    cls = None
    for value in adapter.values():
        if isinstance(value, type) and hasattr(value, "_ensure_loaded"):
            cls = value
            break
    assert cls is not None, "no adapter class with _ensure_loaded"
    obj = cls.__new__(cls)
    obj._llm = None
    obj._model_path = "/nonexistent/model.gguf"
    obj.model_config = model_config
    obj._ensure_loaded()


def test_threads_absent_keeps_library_default(fake_llama):
    _load({"n_ctx": 512})
    assert "n_threads" not in fake_llama.last_kwargs
    assert "n_threads_batch" not in fake_llama.last_kwargs


def test_threads_present_are_passed(fake_llama):
    _load({"n_threads": 2, "n_threads_batch": 2})
    assert fake_llama.last_kwargs["n_threads"] == 2
    assert fake_llama.last_kwargs["n_threads_batch"] == 2


def test_threads_none_is_ignored(fake_llama):
    _load({"n_threads": None})
    assert "n_threads" not in fake_llama.last_kwargs
