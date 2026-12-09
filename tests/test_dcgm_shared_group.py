"""45.8 bug 11: one DCGM group per process, released once at the end."""
import sys
import types

import core.readers.gpu_collector as mod

COUNTS = {"group": 0, "fg": 0, "handle": 0, "del": 0}


class _H:
    def __init__(self, **kw): COUNTS["handle"] += 1
    def GetSystem(self): return object()
    def Disconnect(self): pass


class _G:
    def __init__(self, *a, **kw):
        COUNTS["group"] += 1
        self.samples = types.SimpleNamespace(WatchFields=lambda *a: None)
    def AddGpu(self, i): pass
    def Delete(self): COUNTS["del"] += 1


class _FG:
    def __init__(self, *a, **kw): COUNTS["fg"] += 1
    def Delete(self): COUNTS["del"] += 1


def test_fifty_backends_one_group(monkeypatch):
    fake = types.SimpleNamespace(DcgmHandle=_H, DcgmGroup=_G, DcgmFieldGroup=_FG)
    monkeypatch.setitem(sys.modules, "pydcgm", fake)
    monkeypatch.setitem(sys.modules, "dcgm_fields", types.SimpleNamespace())
    monkeypatch.setattr(mod, "_ensure_dcgm_bindings", lambda: None)
    # Start clean whatever an earlier test left in the shared slot.
    monkeypatch.setattr(mod.DCGMBackend, "_SHARED", None)
    for k in COUNTS: COUNTS[k] = 0
    for _ in range(50):  # one backend per run
        b = mod.DCGMBackend()
        assert b.is_available()
        b.cleanup()  # per run cleanup must not delete the shared group
    assert (COUNTS["handle"], COUNTS["group"], COUNTS["fg"], COUNTS["del"]) == (1, 1, 1, 0)
    mod.DCGMBackend.release_shared()
    assert COUNTS["del"] == 2 and mod.DCGMBackend._SHARED is None


def test_release_shared_never_raises(monkeypatch):
    """A shared object missing Delete is logged, not raised (45.9)."""
    monkeypatch.setattr(mod.DCGMBackend, "_SHARED", (object(), None, object(), object()))
    mod.DCGMBackend.release_shared()
    assert mod.DCGMBackend._SHARED is None
