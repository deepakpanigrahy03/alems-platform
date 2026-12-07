"""
alems migrate fills a gap of additive migrations (the 2026-12-07 Mac case) and still
refuses a gap that holds a destructive statement.
"""
import importlib.util
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]


def _migrate_module():
    """Load scripts/tools/alems_migrate.py by path (scripts is not a package)."""
    spec = importlib.util.spec_from_file_location("alems_migrate", REPO / "scripts/tools/alems_migrate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mac_gap_v125_to_v128_is_fillable():
    """The real v125 to v128 files (merged after v129 to v131) are all additive."""
    m = _migrate_module()
    repo_files = m.discover_repo_files(m.SCHEMA_DIR, "v")
    assert m._unsafe_gap_statements(repo_files, {125, 126, 127, 128}) == []


@pytest.mark.parametrize("stmt", [
    "ALTER TABLE runs DROP COLUMN x",
    "ALTER TABLE runs RENAME COLUMN a TO b",
    "DROP TABLE runs",
    "UPDATE runs SET x = 0",
    "DELETE FROM runs",
])
def test_destructive_statements_block(stmt):
    """Statements that remove or rewrite data are never applied out of order."""
    assert not _migrate_module()._is_additive_statement(stmt)


@pytest.mark.parametrize("stmt", [
    "-- comment only",
    "ALTER TABLE spans ADD COLUMN start_mono_ns INTEGER",
    "CREATE TABLE IF NOT EXISTS t (a INTEGER)",
    "CREATE INDEX IF NOT EXISTS i ON t(a)",
    "DROP TRIGGER IF EXISTS trg_exp_type_insert",
    "INSERT INTO schema_version (version, applied_at, description) VALUES (125, datetime('now'), 'x')",
])
def test_additive_statements_pass(stmt):
    """Adds and trigger, view or index replacements are safe."""
    assert _migrate_module()._is_additive_statement(stmt)


def test_unsafe_gap_file_is_named(tmp_path):
    """A gap file with a destructive statement is reported with its file name."""
    m = _migrate_module()
    f = tmp_path / "v200_drop.sql"
    f.write_text("ALTER TABLE runs ADD COLUMN a INTEGER;\nDROP TABLE old_stuff;\n")
    unsafe = m._unsafe_gap_statements({200: f}, {200})
    assert len(unsafe) == 1 and unsafe[0].startswith("v200_drop.sql: DROP TABLE")
