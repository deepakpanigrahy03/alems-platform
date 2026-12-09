"""
alems sequence must not exit 0 when no treatment step completed, and a stale
sandbox models.yaml must be reported.
"""
import logging
import sqlite3
import types

import yaml

from core.cli import cmd_sequence
from core import models_loader

STEPS_TABLE = "energy_validation_seq_steps"


def _store(statuses):
    """In-memory store holding one session with treatment attempts of the given statuses."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE energy_validation_seq_sessions (session_id INTEGER)")
    conn.execute("CREATE TABLE %s (step_id INTEGER, session_id INTEGER, role TEXT)" % STEPS_TABLE)
    conn.execute("CREATE TABLE energy_validation_seq_attempts "
                 "(step_id INTEGER, execution_status TEXT, reason_code TEXT)")
    conn.execute("INSERT INTO energy_validation_seq_sessions VALUES (1)")
    for i, status in enumerate(statuses):
        conn.execute("INSERT INTO %s VALUES (?, 1, 'treatment')" % STEPS_TABLE, (i,))
        conn.execute("INSERT INTO energy_validation_seq_attempts VALUES (?, ?, 'provider_missing')", (i, status))
    return types.SimpleNamespace(db=types.SimpleNamespace(conn=conn))


def test_all_skipped_exits_nonzero():
    """Every treatment skipped: exit 4."""
    db = _store(["skipped", "skipped"])
    assert cmd_sequence._treatment_gate(db, cmd_sequence._latest_session_id(db), 0) == 4


def test_one_completed_keeps_zero():
    """At least one treatment completed: exit 0 kept."""
    db = _store(["skipped", "completed"])
    assert cmd_sequence._treatment_gate(db, 1, 0) == 0


def test_other_codes_untouched():
    """Crash and interrupt codes pass through."""
    db = _store(["skipped"])
    assert cmd_sequence._treatment_gate(db, 1, 130) == 130


def test_missing_provider_is_warned(tmp_path, monkeypatch, caplog):
    """A sandbox copy without an engine provider produces a warning naming it."""
    engine = tmp_path / "engine.yaml"
    engine.write_text(yaml.safe_dump({"providers": {"vllm_local": {}, "llama_server_local": {}}}))
    sandbox = tmp_path / "sandbox.yaml"
    monkeypatch.setattr(models_loader, "_ENGINE_YAML_PATH", engine)
    with caplog.at_level(logging.WARNING):
        models_loader._warn_sandbox_provider_drift(sandbox, {"vllm_local": {}})
    assert "llama_server_local" in caplog.text
