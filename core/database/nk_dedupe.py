"""Move old duplicate natural keys aside before the unique indexes are built (46.22).

create_tables() builds the INV-D1 unique indexes (CREATE_NATURAL_KEY_INDEXES)
on stores that may already hold rows written before the indexes existed.
One duplicate key used to stop the whole sync with an IntegrityError.

For every unique index that does not exist yet, this keeps the first row of
each duplicate key (lowest rowid), copies every other row as JSON into
quarantine_duplicates, and deletes it from the source table. Nothing is lost:
each moved row can be read back from quarantine_duplicates.

Keys with a NULL column are left alone, because SQLite unique indexes treat
NULLs as distinct, so those rows never block the index.
"""

import json
import re
import time

_INDEX_RE = re.compile(
    r"CREATE\s+UNIQUE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+(\w+)\s+ON\s+(\w+)\s*\(([^)]*)\)",
    re.IGNORECASE | re.DOTALL,
)

QUARANTINE_DDL = """
CREATE TABLE IF NOT EXISTS quarantine_duplicates (
    quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name    TEXT NOT NULL,
    index_name    TEXT NOT NULL,
    key_json      TEXT NOT NULL,
    row_json      TEXT NOT NULL,
    moved_at_ns   INTEGER NOT NULL
)
"""


def parse_unique_indexes(sql):
    """Return [(index_name, table, [columns])] from a block of CREATE UNIQUE INDEX statements."""
    out = []
    for m in _INDEX_RE.finditer(sql):
        cols = [c.strip() for c in m.group(3).split(",") if c.strip()]
        out.append((m.group(1), m.group(2), cols))
    return out


def _json_default(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex()
    return str(v)


def quarantine_nk_duplicates(conn, sql=None, log=print):
    """Quarantine duplicate keys for every unique index not yet built.

    Returns {table_name: rows_moved} for the tables where rows were moved.
    """
    if sql is None:
        from core.database.schema import CREATE_NATURAL_KEY_INDEXES as sql

    moved = {}
    for index_name, table, cols in parse_unique_indexes(sql):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (index_name,)
        ).fetchone()
        if exists:
            continue
        names = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}
        if not names or not set(cols) <= names:
            continue

        keys = ", ".join(cols)
        not_null = " AND ".join("%s IS NOT NULL" % c for c in cols)
        cur = conn.execute(
            "SELECT rowid AS _nk_rowid, * FROM {t} WHERE {nn} AND rowid NOT IN "
            "(SELECT MIN(rowid) FROM {t} WHERE {nn} GROUP BY {k})".format(
                t=table, nn=not_null, k=keys
            )
        )
        colnames = [d[0] for d in cur.description]
        rows = [dict(zip(colnames, tuple(r))) for r in cur.fetchall()]
        if not rows:
            continue

        conn.execute(QUARANTINE_DDL)
        now = time.time_ns()
        for row in rows:
            rid = row.pop("_nk_rowid")
            key = {c: row.get(c) for c in cols}
            conn.execute(
                "INSERT INTO quarantine_duplicates "
                "(table_name, index_name, key_json, row_json, moved_at_ns) VALUES (?,?,?,?,?)",
                (
                    table,
                    index_name,
                    json.dumps(key, default=_json_default),
                    json.dumps(row, default=_json_default),
                    now,
                ),
            )
            conn.execute("DELETE FROM %s WHERE rowid=?" % table, (rid,))
        moved[table] = len(rows)
        if log:
            log("  %s: %d duplicate row(s) moved to quarantine_duplicates" % (table, len(rows)))
    return moved
