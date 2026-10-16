#!/usr/bin/env python3
"""
laya_goals_from_ledgers.py: RAF run ledgers to the goals CSV that
laya_export.py reads (goal_id, task, cls, point, policy, item_id, source).

Rules (coordinator, 2026-10-16):
1. Per (item_id, policy) keep the highest goal_id: reruns replace the goals
   they rerun, and superseded goals drop out.
2. Valid goals only: a ledger row is valid when its validity list is empty.
3. Goals with no injected failure (cls "none", e.g. policy B0) are kept out:
   they have no recovery attempt, so they give no Laya example.
Reads files only; never opens the store.
"""

import argparse
import csv
import json
import sys
from collections import Counter
from typing import Dict, List, Optional

FIELDS = ["goal_id", "task", "cls", "point", "policy", "item_id", "source"]


def load(paths: List[str]) -> List[Dict]:
    """Ledger rows from several JSONL files, in file order."""
    rows = []
    for p in paths:
        with open(p) as fh:
            rows += [json.loads(l) for l in fh if l.strip()]
    return rows


def select(rows: List[Dict], source: str) -> (List[Dict], Dict[str, int]):
    """Apply the three rules; return goal rows and counts of what was dropped."""
    best: Dict[tuple, Dict] = {}
    for r in rows:
        key = (r["item_id"], r["plan"]["policy"])
        if key not in best or r["goal_id"] > best[key]["goal_id"]:
            best[key] = r
    stats = Counter(ledger_rows=len(rows), superseded=len(rows) - len(best))
    out = []
    for r in sorted(best.values(), key=lambda x: x["goal_id"]):
        plan = r["plan"]
        if r.get("validity"):
            stats["invalid"] += 1
            continue
        if plan.get("cls") in (None, "none"):
            stats["no_failure"] += 1
            continue
        out.append({"goal_id": r["goal_id"], "task": plan["task"], "cls": plan["cls"],
                    "point": plan.get("point") or "none", "policy": plan["policy"],
                    "item_id": r["item_id"], "source": source})
    stats["kept"] = len(out)
    return out, dict(stats)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", action="append", required=True, help="repeat for each ledger")
    ap.add_argument("--source", required=True, help="e1, e1b, e2")
    ap.add_argument("--out", required=True, help="goals CSV")
    a = ap.parse_args(argv)
    goals, stats = select(load(a.ledger), a.source)
    with open(a.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(goals)
    stats["by_policy"] = dict(Counter(g["policy"] for g in goals))
    stats["by_cls"] = dict(Counter(g["cls"] for g in goals))
    stats["tasks"] = len({g["task"] for g in goals})
    json.dump(stats, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
