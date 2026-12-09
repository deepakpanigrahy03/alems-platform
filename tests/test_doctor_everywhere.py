"""
alems doctor picks its scope from the caller dir and each machine check reports
the failures seen on 2026-12-05 and 2026-12-07.
"""
import yaml

from core.cli import machine_checks as mc
from core.observability.locations import ENGINE_ROOT


def test_scope_engine(monkeypatch):
    """Called from the engine repo: engine scope."""
    monkeypatch.setenv("ALEMS_CALLER_DIR", str(ENGINE_ROOT))
    assert mc.engine_scope() == ENGINE_ROOT.resolve()


def test_scope_outside(monkeypatch, tmp_path):
    """Called from elsewhere: no scope (doctor exits 2)."""
    monkeypatch.setenv("ALEMS_CALLER_DIR", str(tmp_path))
    assert mc.engine_scope() is None


def test_data_root_inside_engine_fails(monkeypatch):
    """The x86 case: data root inside the engine folder."""
    monkeypatch.setenv("ALEMS_DATA_ROOT", str(ENGINE_ROOT / "data"))
    assert mc.check_data_root()[0] == "FAIL"


def test_data_root_outside_ok(monkeypatch, tmp_path):
    """A data root outside the engine passes."""
    monkeypatch.setenv("ALEMS_DATA_ROOT", str(tmp_path))
    assert mc.check_data_root()[0] == "OK"


def test_missing_store_fails_with_reason(tmp_path):
    """A store path without a file fails and says why."""
    level, message, _fix = mc.check_store(str(tmp_path / "experiments.db"))
    assert level == "FAIL" and "store file not found" in message


def test_sandbox_missing_provider_warns(tmp_path):
    """The Dec 5 case: sandbox models.yaml without an engine provider."""
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "models.yaml").write_text(yaml.safe_dump({"providers": {}}))
    out = mc.check_config_drift(tmp_path)
    assert any(level == "WARN" and "lacks engine providers" in msg for level, msg, _ in out)



def test_venv_matches_pin():
    """The running venv passes when it is the pinned one."""
    import sys
    from pathlib import Path
    assert mc.check_venv(str(Path(sys.prefix) / "bin" / "python"))[0] == "OK"


def test_foreign_venv_fails(tmp_path):
    """A sandbox pinned to another engine's venv fails (the shared venv trap)."""
    assert mc.check_venv(str(tmp_path / "venv" / "bin" / "python"))[0] == "FAIL"
