#!/usr/bin/env python3
"""
Refill goal and attempt task energy from runs (46.18d repair tool).

Between 46.18 (c4f1a46) and 46.18d, _copy_to_attempts named v_goal_attempt
inside an UPDATE on goal_attempt and always failed, so goal_attempt and
goal_execution task and wall energy stayed NULL while runs were complete.
refresh_goal() rebuilds both from runs (law G5); this tool runs it for every
goal whose attempts start in a window. Runs are only read.

Usage:
  python3 scripts/tools/refresh_task_energy.py --store <db> --since 2026-12-20 --dry
  python3 scripts/tools/refresh_task_energy.py --store <db> --since 2026-12-20
Run on a copy of a paper store first, then alems validate energy on it.
"""
import argparse
import calendar
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.attribution.task_energy import refresh_goal  # noqa: E402


def counts(conn, since_ns):
    return conn.execute(
        "SELECT COUNT(*), SUM(task_energy_uj IS NULL), SUM(wall_energy_uj IS NULL) "
        "FROM goal_attempt WHERE started_at_ns >= ? AND run_id > 0", (since_ns,)).fetchone()


def goal_counts(conn, goals):
    if not goals:
        return (0, 0)
    q = ",".join("?" * len(goals))
    return conn.execute("SELECT COUNT(*), SUM(task_energy_uj IS NULL) FROM goal_execution "
                        "WHERE goal_id IN (%s)" % q, goals).fetchone()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", required=True)
    ap.add_argument("--since", required=True, help="UTC date YYYY-MM-DD; goals with attempts started from then")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    since_ns = calendar.timegm(time.strptime(a.since, "%Y-%m-%d")) * 10**9
    conn = sqlite3.connect(a.store, timeout=60)
    goals = [r[0] for r in conn.execute(
        "SELECT DISTINCT goal_id FROM goal_attempt WHERE started_at_ns >= ? AND run_id > 0 ORDER BY goal_id",
        (since_ns,))]
    before, gbefore = counts(conn, since_ns), goal_counts(conn, goals)
    print("store   %s" % a.store)
    print("goals   %d (attempts from %s UTC)" % (len(goals), a.since))
    print("before  attempts %d, no task energy %d, no wall energy %d; goals %d, no task energy %d"
          % (before[0], before[1] or 0, before[2] or 0, gbefore[0], gbefore[1] or 0))
    if a.dry:
        print("DRY: nothing written")
        return 0
    failed = 0
    for g in goals:
        try:
            refresh_goal(g, conn)
        except Exception as exc:
            failed += 1
            print("  goal %s failed: %s" % (g, exc))
    conn.commit()
    after, gafter = counts(conn, since_ns), goal_counts(conn, goals)
    print("after   attempts %d, no task energy %d, no wall energy %d; goals %d, no task energy %d"
          % (after[0], after[1] or 0, after[2] or 0, gafter[0], gafter[1] or 0))
    print("failed goals: %d" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
