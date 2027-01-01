#!/usr/bin/env python3
"""Known answer test of the rescore rules against the store (46.30). Read only.

Author: Deepak Panigrahy

Scores the checked goals with the current rules through the same path as alems rescore
(cmd_rescore._plan, reassess on), with the manual mark ignored, and compares each new pass
with the store's success_assessed. Every checked goal must match: the 38 manual corrections
of 2026-12-30 and the block goals that were already right. With --others it also scores
every other goal and lists those whose verdict would change at a later rescore (nothing written).

  check_scorer_known_answers.py --store DB --benchmark-cache DIR [--goal-from 3962 --goal-to 4105]
                                [--extra 3614] [--others CSV]
"""
import argparse
import csv
import json
import os
import sqlite3
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from core.attribution import rescore as rs          # noqa: E402
from core.cli import cmd_rescore as cr              # noqa: E402
from core.attribution.success_assessment import DEFAULT_CRITERION   # noqa: E402


def main(argv=None):
    p = argparse.ArgumentParser(description="Known answer test of the rescore rules (46.30), read only.")
    p.add_argument("--store", required=True)
    p.add_argument("--benchmark-cache", required=True)
    p.add_argument("--rules", default=os.path.join(ROOT, "config", "rescore_rules.json"))
    p.add_argument("--goal-from", type=int, default=3962)
    p.add_argument("--goal-to", type=int, default=4105)
    p.add_argument("--extra", type=int, nargs="*", default=[3614])
    p.add_argument("--others", help="also score every other goal; write the changed verdicts to this CSV")
    p.add_argument("--expected", help="46.34: CSV goal_id,verdict (published); check only these goals against it")
    a = p.parse_args(argv)
    rules = json.load(open(a.rules))
    expected = None
    if a.expected:                                  # 46.34: published verdicts, not the store
        expected = {}
        for row in csv.DictReader(open(a.expected, newline="")):
            v = (row.get("verdict") or "").strip()
            expected[int(row["goal_id"])] = None if v in ("", "None", "NULL") else int(float(v))
        a.goal_from, a.goal_to, a.extra = min(expected), max(expected), []
    ax, ver = rs.load_scorer(ROOT)
    bench = rs.Benchmarks(a.benchmark_cache)
    con = sqlite3.connect("file:%s?mode=ro" % a.store, uri=True)
    manual = cr._manual_goals(con)
    cr._manual_goals = lambda _con: set()         # this check scores the manual goals too
    rows = cr._plan(con, rules, ax, bench, DEFAULT_CRITERION, True, a.goal_from, a.goal_to)
    for g in a.extra:
        rows += cr._plan(con, rules, ax, bench, DEFAULT_CRITERION, True, g, g)
    bad = []
    n_manual = n_other = 0
    for r in rows:
        if expected is not None and r["goal_id"] not in expected:
            continue
        want, got = (expected[r["goal_id"]] if expected is not None else r["success_assessed"]), r["new_pass"]
        kind = "manual" if r["goal_id"] in manual else "unchanged"
        if want == got:
            n_manual += kind == "manual"
            n_other += kind == "unchanged"
        else:
            bad.append((r["goal_id"], r["task_id"], kind, want, got, r["how"]))
    print("scorer %s · goals %d to %d plus %s · %d goals checked" % (ver, a.goal_from, a.goal_to, a.extra, len(rows)))
    print("  match: %d manual corrections, %d already right" % (n_manual, n_other))
    print("  differ: %d" % len(bad))
    if expected is not None:
        seen = {r["goal_id"]: r["new_pass"] for r in rows if r["goal_id"] in expected}
        print("  expected file: %d goals, %d passes; scored %d goals, %d passes; missing %d" % (
            len(expected), sum(1 for v in expected.values() if v == 1), len(seen),
            sum(1 for v in seen.values() if v == 1), len(set(expected) - set(seen))))
        for _g in sorted(set(expected) - set(seen)):
            bad.append((_g, "missing", "expected", expected[_g], None, "not_scored"))
    for b in bad:
        print("    goal %d %s (%s): store %r, new rules %r, rule %s" % b)
    checked = {r["goal_id"] for r in rows}
    if a.others:
        allrows = cr._plan(con, rules, ax, bench, DEFAULT_CRITERION, True)
        ch = [r for r in allrows if r["goal_id"] not in checked and r["goal_id"] not in manual
              and r["new_pass"] is not None and r["success_assessed"] is not None
              and r["new_pass"] != r["success_assessed"]]
        with open(a.others, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["goal_id", "task_id", "workflow_type", "store", "new_rules", "how", "answer_excerpt"])
            for r in ch:
                w.writerow([r["goal_id"], r["task_id"], r["workflow_type"], r["success_assessed"], r["new_pass"],
                            r["how"], (r["text"] or "")[:300].replace("\n", " ")])
        print("others: %d goals scored, %d would change (%s)" % (len(allrows) - len(checked), len(ch), a.others))
        for (t, s, n), k in sorted(Counter((r["task_id"], r["success_assessed"], r["new_pass"]) for r in ch).items()):
            print("    %-28s %s -> %s: %d" % (t, s, n, k))
    con.close()
    print("PASS" if not bad else "FAIL")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
