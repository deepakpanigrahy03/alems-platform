"""46.18m1: marked foreign-keys-off migration mode."""
import importlib.util
import sqlite3
from pathlib import Path

import pytest

REPO = Path(__file__).resolve()
while not (REPO / "scripts/tools/alems_migrate.py").exists():
    REPO = REPO.parent
spec = importlib.util.spec_from_file_location("alems_migrate_m1", REPO / "scripts/tools/alems_migrate.py")
mig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mig)

MARK = "-- alems: no-transaction, foreign-keys-off\n"
REBUILD = """-- test rebuild of parent
CREATE TABLE parent_new (id INTEGER PRIMARY KEY, label TEXT, status TEXT
    CHECK (status IN ('running','done','aborted')));
INSERT INTO parent_new (id, label, status) SELECT id, label, status FROM parent;
DROP TABLE parent;
ALTER TABLE parent_new RENAME TO parent;
CREATE INDEX idx_parent_status ON parent(status);
"""


def _store(tmp_path):
    db = tmp_path / "s.db"
    c = sqlite3.connect(db, timeout=0.2)
    c.executescript("""
    CREATE TABLE migration_history (id INTEGER PRIMARY KEY, version INTEGER, type TEXT,
      filename TEXT, checksum_sha256 TEXT, applied_at TEXT, tool_version TEXT,
      duration_ms INTEGER, status TEXT, hostname TEXT, machine_id TEXT,
      repo_commit TEXT, source TEXT, UNIQUE(version, type, source));
    CREATE TABLE parent (id INTEGER PRIMARY KEY, label TEXT, status TEXT
      CHECK (status IN ('running','done')));
    CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id));
    INSERT INTO parent VALUES (1,'a','done'),(2,'b','running');
    INSERT INTO child VALUES (10,1),(11,2);
    """)
    c.commit()
    c.execute("PRAGMA foreign_keys = ON")
    return db, c


def _apply(c, tmp_path, body, name="v999_test.sql"):
    p = tmp_path / name
    p.write_text(body)
    mig.apply_one(c, p, 999, "schema", "host", None, "abc")


def _schema(c):
    return c.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()


@pytest.fixture(autouse=True)
def _no_procs(monkeypatch):
    monkeypatch.setattr(mig, "_other_writer_processes", lambda: [])


def test_marker_detected_only_in_header():
    assert mig._is_fk_off_migration(MARK + REBUILD)
    assert mig._is_fk_off_migration("-- v151 title\n" + MARK + "SELECT 1;")
    assert not mig._is_fk_off_migration(REBUILD)
    assert not mig._is_fk_off_migration("SELECT 1;\n" + MARK)


def test_clean_rebuild_applies_and_restores_fk(tmp_path):
    db, c = _store(tmp_path)
    _apply(c, tmp_path, MARK + REBUILD)
    assert c.execute("SELECT status FROM migration_history").fetchone()[0] == "applied"
    assert c.execute("SELECT COUNT(*) FROM parent").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 2
    assert "aborted" in c.execute("SELECT sql FROM sqlite_master WHERE name='parent'").fetchone()[0]
    assert "parent_new" not in c.execute("SELECT sql FROM sqlite_master WHERE name='child'").fetchone()[0]
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_planted_bad_fk_rolls_back_unchanged(tmp_path):
    db, c = _store(tmp_path)
    before = _schema(c)
    rows_before = c.execute("SELECT * FROM parent ORDER BY id").fetchall()
    bad = MARK + REBUILD + "INSERT INTO child VALUES (99, 12345);\n"
    with pytest.raises(mig.MigrationError, match="foreign_key_check"):
        _apply(c, tmp_path, bad)
    assert _schema(c) == before
    assert c.execute("SELECT * FROM parent ORDER BY id").fetchall() == rows_before
    assert c.execute("SELECT COUNT(*) FROM child WHERE id = 99").fetchone()[0] == 0
    assert c.execute("SELECT status FROM migration_history").fetchone()[0] == "failed"
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_refuses_when_other_writer_holds_store(tmp_path):
    db, c = _store(tmp_path)
    before = _schema(c)
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        # refused either at the history row (writer lock) or by the
        # foreign-keys-off guard; in both cases nothing changes
        with pytest.raises((mig.MigrationError, sqlite3.OperationalError)):
            _apply(c, tmp_path, MARK + REBUILD)
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert _schema(c) == before
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_refuses_when_run_process_alive(tmp_path, monkeypatch):
    db, c = _store(tmp_path)
    monkeypatch.setattr(mig, "_other_writer_processes", lambda: ["4242: python run_experiment.py"])
    before = _schema(c)
    with pytest.raises(mig.MigrationError, match="run process alive"):
        _apply(c, tmp_path, MARK + REBUILD)
    assert _schema(c) == before


def test_unmarked_migration_keeps_old_path(tmp_path):
    db, c = _store(tmp_path)
    _apply(c, tmp_path, "CREATE TABLE extra (x INTEGER);")
    assert c.execute("SELECT status FROM migration_history").fetchone()[0] == "applied"
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
