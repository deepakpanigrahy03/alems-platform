"""
Parity replay: does this library reproduce every logged E3 controller decision?

Input: JSONL of raf.controller decision payloads (R4's freeze export), one per
line, as the R6 adapter writes them: goal_id, decision_attempt, failure_class,
calls_done, counts, seed, option, decider, decider_used, scores; tokens_context
and tokens_cached when present. Each decision is replayed in thompson mode
from its own logged counts and seed, with previous options rebuilt from the
earlier decisions of the same goal. Parity requires an identical option for
every replayed decision.

    python -m alems_ear.parity --params controller_params.json --decisions e3_decisions.jsonl
"""

import argparse
import json
import sys
from collections import defaultdict
from typing import Any, Dict, List, Optional

from .controller import Controller


def replay(ctl: Controller, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_goal: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    skipped = defaultdict(int)
    for r in rows:
        if r.get("decider_used") not in (None, "beta_p"):
            skipped["decider_%s" % r.get("decider_used")] += 1
            continue
        if r.get("fallback_reason"):
            skipped["fallback"] += 1
            continue
        by_goal[r.get("goal_id")].append(r)
    total, equal, energy_mismatch, mismatches = 0, 0, 0, []
    for goal, recs in by_goal.items():
        recs.sort(key=lambda r: int(r["decision_attempt"]))
        prev: List[str] = []
        for r in recs:
            att = int(r["decision_attempt"])
            d = ctl.decide(failure_class=r["failure_class"], calls_done=int(r["calls_done"]),
                           attempt=att, tokens_context=r.get("tokens_context"),
                           tokens_cached=r.get("tokens_cached"), previous_options=tuple(prev),
                           counts=r.get("counts") or {}, seed=int(r["seed"]), mode="thompson")
            total += 1
            logged_e = {s["option"]: s.get("e_pred") for s in (r.get("scores") or [])}
            mine_e = {s["option"]: s["energy_j"] for s in d["scores"]}
            e_ok = all(logged_e.get(o) is None or mine_e.get(o) is None
                       or abs(logged_e[o] - mine_e[o]) <= 1e-6 * max(1.0, abs(logged_e[o]))
                       for o in logged_e)
            if not e_ok:
                energy_mismatch += 1
            if d["option"] == r["option"]:
                equal += 1
            else:
                mismatches.append({"goal_id": goal, "decision_attempt": att,
                                   "logged": r["option"], "replayed": d["option"],
                                   "energy_matches_log": e_ok})
            prev.append(r["option"])
    return {"replayed": total, "identical": equal,
            "parity": total > 0 and equal == total,
            "energy_mismatch": energy_mismatch, "skipped": dict(skipped),
            "mismatches": mismatches[:50]}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="replay logged controller decisions")
    ap.add_argument("--params", required=True)
    ap.add_argument("--decisions", required=True, help="JSONL of raf.controller payloads")
    a = ap.parse_args(argv)
    ctl = Controller.load(a.params)
    rows = [json.loads(l) for l in open(a.decisions) if l.strip()]
    res = replay(ctl, rows)
    json.dump(res, sys.stdout, indent=2)
    print()
    print("PARITY %s: %d of %d identical" % ("PASS" if res["parity"] else "FAIL",
                                             res["identical"], res["replayed"]))
    return 0 if res["parity"] else 1


if __name__ == "__main__":
    sys.exit(main())
