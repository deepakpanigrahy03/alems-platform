"""46.22: duplicate natural keys are quarantined so the unique index can build."""

import json
import sqlite3

from core.database.nk_dedupe import parse_unique_indexes, quarantine_nk_duplicates
from core.database.schema import CREATE_NATURAL_KEY_INDEXES

LLM_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_nk_llm_interactions
    ON llm_interactions(run_id, step_index, request_start_ns);
"""


def _store():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE llm_interactions (interaction_id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "run_id INTEGER, step_index INTEGER, request_start_ns INTEGER, note TEXT)"
    )
    rows = [
        (14, 2, 1790185131711306932, "first"),
        (14, 2, 1790185131711306932, "second copy"),
        (14, 3, 1790185131711306999, "other"),
        (15, None, 5, "null key a"),
        (15, None, 5, "null key b"),
    ]
    conn.executemany(
        "INSERT INTO llm_interactions (run_id, step_index, request_start_ns, note) VALUES (?,?,?,?)",
        rows,
    )
    return conn


def test_parse_real_index_block():
    parsed = parse_unique_indexes(CREATE_NATURAL_KEY_INDEXES)
    names = [p[0] for p in parsed]
    assert "idx_nk_llm_interactions" in names
    assert len(parsed) == CREATE_NATURAL_KEY_INDEXES.upper().count("CREATE UNIQUE INDEX")


def test_duplicate_moved_and_index_builds():
    conn = _store()
    moved = quarantine_nk_duplicates(conn, sql=LLM_INDEX, log=None)
    assert moved == {"llm_interactions": 1}
    conn.executescript(LLM_INDEX)  # must not raise now
    notes = [r[0] for r in conn.execute("SELECT note FROM llm_interactions ORDER BY interaction_id")]
    assert notes == ["first", "other", "null key a", "null key b"]
    q = conn.execute("SELECT table_name, key_json, row_json FROM quarantine_duplicates").fetchall()
    assert len(q) == 1
    assert q[0][0] == "llm_interactions"
    assert json.loads(q[0][2])["note"] == "second copy"


def test_second_call_is_a_no_op():
    conn = _store()
    quarantine_nk_duplicates(conn, sql=LLM_INDEX, log=None)
    conn.executescript(LLM_INDEX)
    assert quarantine_nk_duplicates(conn, sql=LLM_INDEX, log=None) == {}


def test_missing_table_is_skipped():
    conn = sqlite3.connect(":memory:")
    assert quarantine_nk_duplicates(conn, sql=LLM_INDEX, log=None) == {}
