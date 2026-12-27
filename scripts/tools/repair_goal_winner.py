#!/usr/bin/env python3
"""Write back a goal's winning run from its own attempt rows (46.25).

Author: Deepak Panigrahy

A goal qualifies when goal_execution.winning_run_id IS NULL and exactly one of its attempts has
is_winning = 1, outcome 'success' and a run_id present in runs. That is what the first finish_goal
wrote before the exception path overwrote it (Paper 3 campaign, engine 8512f9b).

  python3 scripts/tools/repair_goal_winner.py --store DB [--goal-from N --goal-to M]   dry run
  ... --apply [--backup FILE]          write; old goal values saved to FILE first
  python3 scripts/tools/repair_goal_winner.py --store DB --undo FILE [--apply]
"""
import argparse
import os
import sqlite3
import sys
import time

COLS = ("status", "success", "winning_run_id", "winning_attempt_id")

SQL_FIND = """
SELECT e.goal_id, a.attempt_id, a.run_id, e.status, e.success, e.winning_run_id, e.winning_attempt_id
FROM goal_execution e
JOIN goal_attempt a ON a.goal_id = e.goal_id AND a.is_winning = 1
JOIN runs r ON r.run_id = a.run_id
WHERE e.winning_run_id IS NULL AND a.outcome = 'success' AND a.run_id > 0
  AND e.goal_id BETWEEN ? AND ?
  AND (SELECT COUNT(*) FROM goal_attempt w WHERE w.goal_id = e.goal_id AND w.is_winning = 1) = 1
ORDER BY e.goal_id
"""


def find(con, lo, hi):
    return con.execute(SQL_FIND, (lo, hi)).fetchall()


def apply(store, rows, backup):
    tmp = backup + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    b = sqlite3.connect(tmp)
    b.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                    "CREATE TABLE goal_old (goal_id INTEGER PRIMARY KEY, %s);" % ", ".join(COLS))
    b.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("store", os.path.realpath(store)), ("created", time.strftime("%Y-%m-%dT%H:%M:%S%z")),
        ("tool", "repair_goal_winner 46.25"), ("state", "applying")])
    b.executemany("INSERT INTO goal_old VALUES (?, ?, ?, ?, ?)", [(r[0],) + tuple(r[3:7]) for r in rows])
    b.commit()
    b.close()
    os.replace(tmp, backup)                      # complete and closed before the first store write
    con = sqlite3.connect(store, timeout=60)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.executemany("UPDATE goal_execution SET status = 'solved', success = 1, winning_run_id = ?, "
                        "winning_attempt_id = ?, updated_at = CURRENT_TIMESTAMP "
                        "WHERE goal_id = ? AND winning_run_id IS NULL",
                        [(r[2], r[1], r[0]) for r in rows])
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    w = sqlite3.connect(backup)
    w.execute("UPDATE meta SET value = 'applied' WHERE key = 'state'")
    w.commit()
    w.close()


def undo(store, backup, do_apply):
    if not os.path.exists(backup):
        print("STOP  backup file not found: %s" % backup)
        return 2
    b = sqlite3.connect("file:%s?mode=ro" % backup, uri=True)
    meta = dict(b.execute("SELECT key, value FROM meta").fetchall())
    rows = b.execute("SELECT goal_id, %s FROM goal_old" % ", ".join(COLS)).fetchall()
    b.close()
    if meta.get("store") != os.path.realpath(store):
        print("STOP  backup belongs to %s" % meta.get("store"))
        return 2
    if meta.get("state") == "undone":
        print("STOP  this backup was already undone")
        return 2
    print("undo: restore %d goals (backup made %s, state %s)" % (len(rows), meta.get("created"), meta.get("state")))
    if not do_apply:
        print("dry run: nothing written. Add --apply.")
        return 0
    con = sqlite3.connect(store, timeout=60)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.executemany("UPDATE goal_execution SET %s WHERE goal_id = ?" % ", ".join("%s = ?" % c for c in COLS),
                        [tuple(r[1:]) + (r[0],) for r in rows])
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    w = sqlite3.connect(backup)
    w.execute("UPDATE meta SET value = 'undone' WHERE key = 'state'")
    w.commit()
    w.close()
    print("undone")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Write back a goal's winning run from its attempt rows (46.25).")
    p.add_argument("--store", required=True)
    p.add_argument("--goal-from", type=int, default=0)
    p.add_argument("--goal-to", type=int, default=2 ** 62)
    p.add_argument("--apply", action="store_true", help="write (default: dry run)")
    p.add_argument("--backup", help="backup file (default: repair_goal_winner_<time>.db next to the store)")
    p.add_argument("--undo", help="backup file of an earlier --apply")
    a = p.parse_args(argv)
    if a.undo:
        return undo(a.store, a.undo, a.apply)
    con = sqlite3.connect("file:%s?mode=ro" % a.store, uri=True)
    rows = find(con, a.goal_from, a.goal_to)
    con.close()
    print("store %s" % a.store)
    print("goals %d to %d: %d to repair (winning attempt with a run, goal without one)"
          % (a.goal_from, min(a.goal_to, 10 ** 9), len(rows)))
    if rows:
        print("first: goal %d attempt %d run %d; last: goal %d attempt %d run %d"
              % (rows[0][0], rows[0][1], rows[0][2], rows[-1][0], rows[-1][1], rows[-1][2]))
    if not a.apply:
        print("dry run: nothing written. Add --apply.")
        return 0
    if not rows:
        print("nothing to write")
        return 0
    backup = a.backup or os.path.join(os.path.dirname(os.path.abspath(a.store)),
                                      "repair_goal_winner_%s.db" % time.strftime("%Y%m%d_%H%M%S"))
    if os.path.exists(backup):
        print("STOP  backup file exists: %s" % backup)
        return 2
    apply(a.store, rows, backup)
    print("applied: %d goals solved with their winning run; backup %s" % (len(rows), backup))
    print("undo with: python3 %s --store %s --undo %s --apply" % (os.path.abspath(__file__), a.store, backup))
    return 0


if __name__ == "__main__":
    sys.exit(main())
