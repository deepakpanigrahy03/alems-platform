"""Row level backup and undo for alems rescore (46.24).

Author: Deepak Panigrahy

A rescore changes a few columns of a few thousand rows. Copying a large store to
protect them is slow and cannot be done safely while a run writes to it. Instead:

  snapshot()  saves the old values of exactly the rows the rescore will change, to a
              small sqlite file, written to a temporary name and renamed, so the file
              is complete and closed before the first write to the store.
  Recorder    records each output_quality row the rescore adds (quality id and attempt
              id), committed one by one, so an undo works after a stop partway through.
  undo()      puts the old values back and deletes only the recorded added rows, in one
              short transaction. The attempt id is matched too, so a row a live run wrote
              is never deleted, even if sqlite reused a rolled back id.

Tables and columns written by rescore.apply_rows (read from the code, 46.24):
  goal_attempt     pass_fail, normalized_score, completed, verified_correct,
                   infra_failure, verifier_failure, verifier_version, verifier_evidence
  goal_execution   success_assessed, success_criterion, success_assessed_by
  output_quality, output_quality_judges   append only INSERTs (history by design, v094)
"""
import hashlib
import os
import sqlite3
import time

ATTEMPT_COLS = ("pass_fail", "normalized_score", "completed", "verified_correct",
                "infra_failure", "verifier_failure", "verifier_version", "verifier_evidence")
GOAL_COLS = ("success_assessed", "success_criterion", "success_assessed_by")

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE attempt_old (attempt_id INTEGER PRIMARY KEY, %s);
CREATE TABLE goal_old (goal_id INTEGER PRIMARY KEY, %s);
CREATE TABLE quality_new (quality_id INTEGER NOT NULL, attempt_id INTEGER NOT NULL,
                          PRIMARY KEY (quality_id, attempt_id));
""" % (", ".join(ATTEMPT_COLS), ", ".join(GOAL_COLS))


def default_path(store):
    """rescore_backup_<local time>.db next to the store."""
    d = os.path.dirname(os.path.abspath(store))
    return os.path.join(d, "rescore_backup_%s.db" % time.strftime("%Y%m%d_%H%M%S"))


def _sha256(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except (OSError, TypeError):
        return ""


def _ids(rows, key):
    return sorted({r[key] for r in rows if r.get(key) is not None})


def _fetch(con, table, idcol, cols, ids):
    out = []
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        q = "SELECT %s, %s FROM %s WHERE %s IN (%s)" % (
            idcol, ", ".join(cols), table, idcol, ",".join("?" * len(part)))
        out.extend(con.execute(q, part).fetchall())
    return out


def snapshot(con, rows, path, store, rules_path, assessed_by):
    """Save the old values of every row the planned rescore can change; returns (attempts, goals)."""
    a_rows = _fetch(con, "goal_attempt", "attempt_id", ATTEMPT_COLS, _ids(rows, "attempt_id"))
    g_rows = _fetch(con, "goal_execution", "goal_id", GOAL_COLS, _ids(rows, "goal_id"))
    tmp = path + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    b = sqlite3.connect(tmp)
    try:
        b.executescript(SCHEMA)
        b.executemany("INSERT INTO meta VALUES (?, ?)", [
            ("store", os.path.realpath(store)),
            ("created", time.strftime("%Y-%m-%dT%H:%M:%S%z")),
            ("rules", os.path.abspath(rules_path) if rules_path else ""),
            ("rules_sha256", _sha256(rules_path)),
            ("assessed_by", assessed_by),
            ("state", "applying"),
        ])
        b.executemany("INSERT INTO attempt_old VALUES (%s)" % ",".join("?" * (1 + len(ATTEMPT_COLS))), a_rows)
        b.executemany("INSERT INTO goal_old VALUES (%s)" % ",".join("?" * (1 + len(GOAL_COLS))), g_rows)
        b.commit()
    finally:
        b.close()
    os.replace(tmp, path)
    return len(a_rows), len(g_rows)


class Recorder:
    """Records each output_quality row the rescore adds; one commit per row."""

    def __init__(self, path):
        self.b = sqlite3.connect(path)
        self.n = 0

    def add(self, quality_id, attempt_id):
        self.b.execute("INSERT OR IGNORE INTO quality_new VALUES (?, ?)", (quality_id, attempt_id))
        self.b.commit()
        self.n += 1

    def close(self, state="applied"):
        self.b.execute("UPDATE meta SET value = ? WHERE key = 'state'", (state,))
        self.b.commit()
        self.b.close()


def undo(store, path, apply=False):
    """Put back the rows saved in path; dry run unless apply. Returns a process exit code."""
    if not os.path.exists(path):
        print("STOP  backup file not found: %s" % path)
        return 2
    b = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        meta = dict(b.execute("SELECT key, value FROM meta").fetchall())
        a_rows = b.execute("SELECT attempt_id, %s FROM attempt_old" % ", ".join(ATTEMPT_COLS)).fetchall()
        g_rows = b.execute("SELECT goal_id, %s FROM goal_old" % ", ".join(GOAL_COLS)).fetchall()
        q_rows = b.execute("SELECT quality_id, attempt_id FROM quality_new").fetchall()
    finally:
        b.close()
    if meta.get("store") != os.path.realpath(store):
        print("STOP  backup belongs to %s, not %s" % (meta.get("store"), os.path.realpath(store)))
        return 2
    if meta.get("state") == "undone":
        print("STOP  this backup was already undone")
        return 2
    print("backup %s (made %s, state %s, %s)" % (path, meta.get("created"), meta.get("state"), meta.get("assessed_by")))
    print("restore: %d attempts, %d goals; delete: %d added quality rows" % (len(a_rows), len(g_rows), len(q_rows)))
    if not apply:
        print("dry run: nothing written. Add --apply.")
        return 0
    con = sqlite3.connect(store, timeout=60)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.executemany("UPDATE goal_attempt SET %s WHERE attempt_id = ?" % ", ".join("%s = ?" % c for c in ATTEMPT_COLS),
                        [tuple(r[1:]) + (r[0],) for r in a_rows])
        con.executemany("UPDATE goal_execution SET %s WHERE goal_id = ?" % ", ".join("%s = ?" % c for c in GOAL_COLS),
                        [tuple(r[1:]) + (r[0],) for r in g_rows])
        con.executemany("DELETE FROM output_quality_judges WHERE quality_id = ? AND attempt_id = ?", q_rows)
        con.executemany("DELETE FROM output_quality WHERE rowid = ? AND attempt_id = ?", q_rows)
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    w = sqlite3.connect(path)
    w.execute("UPDATE meta SET value = 'undone' WHERE key = 'state'")
    w.commit()
    w.close()
    print("undone")
    return 0
