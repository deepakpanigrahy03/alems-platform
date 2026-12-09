"""45.8 bug 7: llama_cpp model loads once per process and is freed at the end."""
import sys
import types

import core.execution.adapters.llama_cpp as mod


class _FakeLlama:
    """Counts loads and closes instead of touching a real GGUF file."""
    loads = 0
    closes = 0

    def __init__(self, **kw):
        _FakeLlama.loads += 1
        self.kw = kw

    def close(self):
        _FakeLlama.closes += 1


def _adapter(path="/m/a.gguf", n_ctx=512):
    # Bypass __init__: it needs a full provider config we do not test here.
    a = mod.LlamaCppAdapter.__new__(mod.LlamaCppAdapter)
    a._model_path = path
    a.model_config = {"n_ctx": n_ctx}
    a._llm = None
    return a


def _setup(monkeypatch):
    monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(Llama=_FakeLlama))
    _FakeLlama.loads = _FakeLlama.closes = 0
    mod.release_shared_models()


def test_one_load_for_many_runs_and_free_at_end(monkeypatch):
    _setup(monkeypatch)
    for _ in range(10):  # one adapter per run, as the executors do
        _adapter()._ensure_loaded()
    assert _FakeLlama.loads == 1
    mod.release_shared_models()
    assert _FakeLlama.closes == 1
    assert mod._LLAMA_CACHE == {}


def test_changed_key_frees_old_then_loads_new(monkeypatch):
    _setup(monkeypatch)
    _adapter(n_ctx=512)._ensure_loaded()
    _adapter(n_ctx=2048)._ensure_loaded()
    assert _FakeLlama.loads == 2 and _FakeLlama.closes == 1
    mod.release_shared_models()


def test_changed_threads_reload(monkeypatch):
    """Merge with 46: a different thread count is a different model load."""
    _setup(monkeypatch)
    a = _adapter(); a._ensure_loaded()
    b = _adapter(); b.model_config["n_threads"] = 4; b._ensure_loaded()
    assert _FakeLlama.loads == 2 and _FakeLlama.closes == 1
    mod.release_shared_models()
