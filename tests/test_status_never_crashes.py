"""
A data root inside the engine must not crash the CLI, and status must say why
the schema is unknown.
"""
import os
import sqlite3

from core.cli import dev_status


def test_missing_store_reason(tmp_path):
    """A store path with no file names the fix."""
    assert "store file not found" in dev_status._schema_reason(str(tmp_path / "experiments.db"))


def test_dangling_symlink_reason(tmp_path):
    """The x86 case: a link whose target was deleted."""
    link = tmp_path / "experiments.db"
    os.symlink(str(tmp_path / "gone.db"), str(link))
    assert dev_status._schema_reason(str(link)).startswith("symlink target missing")


def test_empty_store_reason(tmp_path):
    """A store file without migration_history says to migrate."""
    db = tmp_path / "experiments.db"
    sqlite3.connect(str(db)).close()
    assert "no migration_history table" in dev_status._schema_reason(str(db))


def test_cli_logging_survives_engine_data_root(monkeypatch, capsys):
    """A refused data root (inside the engine) is reported on stderr; the CLI setup returns."""
    from core.observability import locations, setup

    def refused():
        raise ValueError("log path inside engine root refused: /engine/data")

    monkeypatch.setattr(locations, "host_dirs_configured", refused)
    monkeypatch.setattr(setup, "_STATE", dict(setup._STATE, key=None))  # force a fresh setup
    setup.setup_logging("cli")  # must not raise
    err = capsys.readouterr().err
    assert "engine root refused" in err and "ALEMS_DATA_ROOT" in err
