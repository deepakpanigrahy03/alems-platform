#!/usr/bin/env python3
"""Apply a reviewed CSV of goal verdicts to the store (46.29).

Author: Deepak Panigrahy

CSV columns: goal_id, verdict (1 or 0), verdict_before, part, task_id, workflow, reason.
Every verdict_before must equal the store's success_assessed, or nothing is written.
Written per goal: goal_execution.success_assessed, success_criterion (pass_fail), success_assessed_by
(manual:<csv name>); on its winning attempt: pass_fail, normalized_score, verified_correct, and
verifier_evidence = {"manual_correction": reason, "previous_evidence": old}. alems rescore skips these goals.

  apply_verdict_corrections.py --store DB --csv FILE            dry run
  ... --apply [--backup FILE]                                  write; old values saved first
  apply_verdict_corrections.py --store DB --undo FILE [--apply]
"""
import argparse
import csv
import json
import os
import sqlite3
import sys
import time

GCOLS = ("success_assessed", "success_criterion", "success_assessed_by")
ACOLS = ("pass_fail", "normalized_score", "verified_correct", "verifier_evidence")


def read_csv(path):
    rows = []
    for r in csv.DictReader(open(path, newline="")):
        v, b = r["verdict"].strip(), r["verdict_before"].strip()
        if v not in ("0", "1"):
            sys.exit("STOP  goal %s: verdict must be 0 or 1, got %r" % (r["goal_id"], v))
        rows.append({"goal_id": int(r["goal_id"]), "verdict": int(v),
                     "before": None if b in ("", "None", "NULL") else int(b),
                     "task_id": r.get("task_id", ""), "reason": r["reason"].strip()})
    ids = [r["goal_id"] for r in rows]
    if len(ids) != len(set(ids)):
        sys.exit("STOP  a goal appears twice in the CSV")
    return rows


def winning_attempt(con, goal_id):
    r = con.execute("SELECT attempt_id FROM goal_attempt WHERE goal_id = ? AND is_winning = 1", (goal_id,)).fetchall()
    if len(r) == 1:
        return r[0][0]
    r = con.execute("SELECT attempt_id FROM goal_attempt WHERE goal_id = ?", (goal_id,)).fetchall()
    return r[0][0] if len(r) == 1 else None


def plan(con, rows):
    out, bad = [], []
    for r in rows:
        g = con.execute("SELECT success_assessed, success_criterion, success_assessed_by, task_id "
                        "FROM goal_execution WHERE goal_id = ?", (r["goal_id"],)).fetchone()
        if g is None:
            bad.append("%d: not in the store" % r["goal_id"]); continue
        if g[0] != r["before"]:
            bad.append("%d: store %r, csv verdict_before %r" % (r["goal_id"], g[0], r["before"])); continue
        if r["task_id"] and g[3] != r["task_id"]:
            bad.append("%d: store task %s, csv %s" % (r["goal_id"], g[3], r["task_id"])); continue
        aid = winning_attempt(con, r["goal_id"])
        if aid is None:
            bad.append("%d: no single winning attempt" % r["goal_id"]); continue
        a = con.execute("SELECT %s FROM goal_attempt WHERE attempt_id = ?" % ", ".join(ACOLS), (aid,)).fetchone()
        out.append(dict(r, attempt_id=aid, gold=tuple(g[:3]), aold=tuple(a)))
    return out, bad


def apply(store, todo, src, backup):
    tmp = backup + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    b = sqlite3.connect(tmp)
    b.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                    "CREATE TABLE goal_old (goal_id INTEGER PRIMARY KEY, %s);"
                    "CREATE TABLE attempt_old (attempt_id INTEGER PRIMARY KEY, %s);"
                    % (", ".join(GCOLS), ", ".join(ACOLS)))
    b.executemany("INSERT INTO meta VALUES (?, ?)", [("store", os.path.realpath(store)), ("csv", src),
                  ("created", time.strftime("%Y-%m-%dT%H:%M:%S%z")), ("state", "applying")])
    b.executemany("INSERT INTO goal_old VALUES (?, ?, ?, ?)", [(t["goal_id"],) + t["gold"] for t in todo])
    b.executemany("INSERT INTO attempt_old VALUES (?, ?, ?, ?, ?)", [(t["attempt_id"],) + t["aold"] for t in todo])
    b.commit()
    b.close()
    os.replace(tmp, backup)                      # complete and closed before the first store write
    by = "manual:%s" % os.path.basename(src)
    con = sqlite3.connect(store, timeout=60)
    try:
        con.execute("BEGIN IMMEDIATE")
        for t in todo:
            con.execute("UPDATE goal_execution SET success_assessed = ?, success_criterion = 'pass_fail', "
                        "success_assessed_by = ? WHERE goal_id = ?", (t["verdict"], by, t["goal_id"]))
            ev = json.dumps({"manual_correction": t["reason"], "source": by, "previous_evidence": t["aold"][3]})
            con.execute("UPDATE goal_attempt SET pass_fail = ?, normalized_score = ?, verified_correct = ?, "
                        "verifier_evidence = ? WHERE attempt_id = ?",
                        (t["verdict"], float(t["verdict"]), t["verdict"], ev, t["attempt_id"]))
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
    b = sqlite3.connect("file:%s?mode=ro" % backup, uri=True)
    meta = dict(b.execute("SELECT key, value FROM meta").fetchall())
    g = b.execute("SELECT goal_id, %s FROM goal_old" % ", ".join(GCOLS)).fetchall()
    a = b.execute("SELECT attempt_id, %s FROM attempt_old" % ", ".join(ACOLS)).fetchall()
    b.close()
    if meta.get("store") != os.path.realpath(store):
        print("STOP  backup belongs to %s" % meta.get("store")); return 2
    if meta.get("state") == "undone":
        print("STOP  already undone"); return 2
    print("undo: %d goals, %d attempts (csv %s, made %s)" % (len(g), len(a), meta.get("csv"), meta.get("created")))
    if not do_apply:
        print("dry run: nothing written. Add --apply."); return 0
    con = sqlite3.connect(store, timeout=60)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.executemany("UPDATE goal_execution SET %s WHERE goal_id = ?" % ", ".join("%s = ?" % c for c in GCOLS),
                        [tuple(r[1:]) + (r[0],) for r in g])
        con.executemany("UPDATE goal_attempt SET %s WHERE attempt_id = ?" % ", ".join("%s = ?" % c for c in ACOLS),
                        [tuple(r[1:]) + (r[0],) for r in a])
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
    p = argparse.ArgumentParser(description="Apply a reviewed CSV of goal verdicts (46.29).")
    p.add_argument("--store", required=True)
    p.add_argument("--csv")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--backup")
    p.add_argument("--undo")
    a = p.parse_args(argv)
    if a.undo:
        return undo(a.store, a.undo, a.apply)
    if not a.csv:
        sys.exit("give --csv FILE")
    rows = read_csv(a.csv)
    con = sqlite3.connect("file:%s?mode=ro" % a.store, uri=True)
    todo, bad = plan(con, rows)
    con.close()
    print("csv %s: %d goals (set to 1: %d, set to 0: %d)" % (a.csv, len(rows),
          sum(r["verdict"] == 1 for r in rows), sum(r["verdict"] == 0 for r in rows)))
    if bad:
        print("STOP  %d goal(s) differ from the CSV; nothing written:" % len(bad))
        for x in bad:
            print("  " + x)
        return 2
    print("verdict_before matches the store for all %d goals" % len(todo))
    if not a.apply:
        print("dry run: nothing written. Add --apply.")
        return 0
    backup = a.backup or os.path.join(os.path.dirname(os.path.abspath(a.store)),
                                      "verdict_corrections_%s.db" % time.strftime("%Y%m%d_%H%M%S"))
    if os.path.exists(backup):
        sys.exit("STOP  backup exists: %s" % backup)
    apply(a.store, todo, os.path.abspath(a.csv), backup)
    print("applied: %d verdicts; backup %s" % (len(todo), backup))
    print("undo with: python3 %s --store %s --undo %s --apply" % (os.path.abspath(__file__), a.store, backup))
    return 0


if __name__ == "__main__":
    sys.exit(main())
