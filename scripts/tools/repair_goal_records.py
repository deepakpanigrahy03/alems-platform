#!/usr/bin/env python3
"""One time repair of three goal records (46.32b). Dry run unless --apply.

Author: Deepak Panigrahy

  repair_goal_records.py --store DB                 dry run: shows the rows and what would change
  repair_goal_records.py --store DB --apply         row backup first, then one transaction
  repair_goal_records.py --store DB --undo FILE [--apply]

3445: stopped by HeatGuard at its ceiling 2026-12-23 18:57:04Z (95.2 C, exit 81), left running.
Its outcome keeps the start placeholder: NOT NULL with no neutral value, and it carries no meaning
once abort_reason is set (schema; v_goal_attempt leaves the row out).
3942, 3946: pilot 1 goals, excluded; verdicts cleared and marked manual so rescore skips them.
The frozen Paper 3 snapshot is refused.
"""
import argparse
import os
import sqlite3
import sys
import time

FROZEN = ("/home/dpani/paper3_frozen_",)
HEAT_GOAL = 3445
HEAT_END = "2026-12-23 18:57:04+00:00"
HEAT_END_NS = 1798052224000000000
PILOT_GOALS = (3942, 3946)
MARK = "manual:pilot1_excluded"
A_COLS = ("status", "abort_reason", "finished_at", "finished_at_ns",
          "pass_fail", "normalized_score", "verified_correct")
G_COLS = ("success_assessed", "success_criterion", "success_assessed_by")


def cols(con, table):
    return {r[1]: r for r in con.execute("PRAGMA table_info(%s)" % table)}


def plan(con):
    """(changes, problems): changes are (table, key column, key, {col: new}) with the old row kept."""
    ac, gc = cols(con, "goal_attempt"), cols(con, "goal_execution")
    probs, out = [], []
    for c in ("status", "abort_reason", "finished_at", "finished_at_ns"):
        if c not in ac:
            probs.append("goal_attempt has no column %s" % c)
    for c in G_COLS:
        if c not in gc:
            probs.append("goal_execution has no column %s" % c)
    if probs:
        return out, probs
    rows = con.execute("SELECT attempt_id, status, outcome, abort_reason, run_id FROM goal_attempt WHERE goal_id = ?",
                       (HEAT_GOAL,)).fetchall()
    run = [r for r in rows if r[1] == "running"]
    if len(run) != 1:
        probs.append("goal %d: expected one running attempt, found %r" % (HEAT_GOAL, rows))
    else:
        out.append(("goal_attempt", "attempt_id", run[0][0],
                    {"status": "cancelled", "abort_reason": "heat_stop", "finished_at": HEAT_END,
                     "finished_at_ns": HEAT_END_NS}))   # 46.32c: outcome keeps its placeholder (schema)
    for g in PILOT_GOALS:
        r = con.execute("SELECT goal_id, success_assessed_by FROM goal_execution WHERE goal_id = ?", (g,)).fetchone()
        if r is None:
            probs.append("goal %d: not in this store" % g)
            continue
        out.append(("goal_execution", "goal_id", g,
                    {"success_assessed": None, "success_criterion": None, "success_assessed_by": MARK}))
        for (aid,) in con.execute("SELECT attempt_id FROM goal_attempt WHERE goal_id = ?", (g,)):
            new = {c: None for c in ("pass_fail", "normalized_score", "verified_correct") if c in ac}
            out.append(("goal_attempt", "attempt_id", aid, new))
    return out, probs


def show(con, changes):
    for t, k, v, new in changes:
        old = con.execute("SELECT %s FROM %s WHERE %s = ?" % (", ".join(new), t, k), (v,)).fetchone()
        print("  %s %s=%s" % (t, k, v))
        for (c, n), o in zip(new.items(), old):
            print("     %-20s %r -> %r" % (c, o, n))


def main(argv=None):
    p = argparse.ArgumentParser(description="Repair goals 3445, 3942, 3946 (46.32b).")
    p.add_argument("--store", required=True)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--backup")
    p.add_argument("--undo")
    a = p.parse_args(argv)
    real = os.path.realpath(a.store)
    if real.startswith(FROZEN):
        print("STOP  %s is the frozen Paper 3 snapshot: never written" % real)
        return 2
    if a.undo:
        return undo(real, a.undo, a.apply)
    con = sqlite3.connect("file:%s?mode=ro" % real, uri=True)
    changes, probs = plan(con)
    print("store %s" % real)
    if probs:
        print("STOP  nothing written:")
        for x in probs:
            print("  " + x)
        return 2
    show(con, changes)
    con.close()
    if not a.apply:
        print("dry run: %d rows would change. Add --apply." % len(changes))
        return 0
    backup = a.backup or os.path.join(os.path.dirname(real), "repair_goal_records_%s.db" % time.strftime("%Y%m%d_%H%M%S"))
    if os.path.exists(backup):
        print("STOP  backup exists: %s" % backup)
        return 2
    con = sqlite3.connect(real, timeout=60)
    b = sqlite3.connect(backup + ".tmp")
    b.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                    "CREATE TABLE old (tbl TEXT, keycol TEXT, keyval INTEGER, col TEXT, value BLOB);")
    b.executemany("INSERT INTO meta VALUES (?, ?)", [("store", real), ("state", "applying"),
                                                     ("created", time.strftime("%Y-%m-%dT%H:%M:%S%z"))])
    for t, k, v, new in changes:
        old = con.execute("SELECT %s FROM %s WHERE %s = ?" % (", ".join(new), t, k), (v,)).fetchone()
        b.executemany("INSERT INTO old VALUES (?, ?, ?, ?, ?)", [(t, k, v, c, o) for c, o in zip(new, old)])
    b.commit(); b.close()
    os.replace(backup + ".tmp", backup)
    try:
        con.execute("BEGIN IMMEDIATE")
        for t, k, v, new in changes:
            con.execute("UPDATE %s SET %s WHERE %s = ?" % (t, ", ".join("%s = ?" % c for c in new), k),
                        tuple(new.values()) + (v,))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    w = sqlite3.connect(backup); w.execute("UPDATE meta SET value = 'applied' WHERE key = 'state'"); w.commit(); w.close()
    print("applied: %d rows; backup %s" % (len(changes), backup))
    print("undo with: python3 %s --store %s --undo %s --apply" % (os.path.abspath(__file__), real, backup))
    return 0


def undo(real, backup, do_apply):
    b = sqlite3.connect("file:%s?mode=ro" % backup, uri=True)
    meta = dict(b.execute("SELECT key, value FROM meta"))
    rows = b.execute("SELECT tbl, keycol, keyval, col, value FROM old").fetchall()
    b.close()
    if meta.get("store") != real:
        print("STOP  backup belongs to %s" % meta.get("store")); return 2
    if meta.get("state") == "undone":
        print("STOP  already undone"); return 2
    print("undo: %d values (made %s)" % (len(rows), meta.get("created")))
    if not do_apply:
        print("dry run: nothing written. Add --apply."); return 0
    con = sqlite3.connect(real, timeout=60)
    try:
        con.execute("BEGIN IMMEDIATE")
        for t, k, v, c, o in rows:
            con.execute("UPDATE %s SET %s = ? WHERE %s = ?" % (t, c, k), (o, v))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    w = sqlite3.connect(backup); w.execute("UPDATE meta SET value = 'undone' WHERE key = 'state'"); w.commit(); w.close()
    print("undone")
    return 0


if __name__ == "__main__":
    sys.exit(main())
