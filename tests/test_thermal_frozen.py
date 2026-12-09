"""--frozen: a store that is not being written is read in place and fingerprinted."""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extensions.thermal_exposure.analysis import store as ST  # noqa: E402


def _db(path):
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    con.close()
    return str(path)


def test_frozen_store_is_read_in_place_and_fingerprinted(tmp_path):
    p = _db(tmp_path / "s.db")
    path, digest = ST.frozen_source(p)
    assert path == p
    assert digest == ST.sha256_file(p)


def test_frozen_refuses_a_journal_file(tmp_path):
    p = _db(tmp_path / "s.db")
    open(p + "-journal", "w").close()
    with pytest.raises(RuntimeError):
        ST.frozen_source(p)


def test_frozen_refuses_a_non_empty_wal(tmp_path):
    p = _db(tmp_path / "s.db")
    with open(p + "-wal", "wb") as f:
        f.write(b"x")
    with pytest.raises(RuntimeError):
        ST.frozen_source(p)


def test_frozen_accepts_an_empty_wal(tmp_path):
    p = _db(tmp_path / "s.db")
    open(p + "-wal", "w").close()
    assert ST.frozen_source(p)[0] == p
