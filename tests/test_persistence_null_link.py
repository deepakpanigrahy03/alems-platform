"""INV-D2 with allow_null_link: a NULL run id is allowed, a dangling run id is not."""
import sqlite3

from core.validation.persistence import TableSpec, _orphan_sql


def _count(allow):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE runs (run_id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TABLE t (run_id INTEGER)")
    conn.execute("INSERT INTO runs VALUES (1)")
    conn.executemany("INSERT INTO t VALUES (?)", [(1,), (None,), (99,)])
    spec = TableSpec("t", "run", ("run_id",), None, True, "", (), allow)
    return conn.execute(_orphan_sql(spec)).fetchone()[0]


def test_null_run_id_is_orphan_by_default():
    assert _count(False) == 2


def test_null_run_id_allowed_when_declared():
    assert _count(True) == 1
