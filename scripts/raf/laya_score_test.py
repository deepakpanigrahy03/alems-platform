#!/usr/bin/env python3
"""
laya_score_test.py: the once only test score on the E3 held out tasks.

No training. Loads the final checkpoint chosen by laya_cv.py (round 2),
scores every E3 recovery attempt once, applies the temperature stored in the
checkpoint meta, and writes predictions.jsonl in laya_eval.py format:
development rows as split "train" (so the Beta baseline is fitted on exactly
the tasks the model was trained on) and E3 rows as split "test".

Guards (each stops the run with a message):
1. The checkpoint's template and export versions equal those of both data
   files, so the model sees text built under the contract it learned.
2. Every test example belongs to a listed held out task.
3. No held out task appears in the development data.

Run laya_eval.py afterwards without --oof: this is the claim bearing result.
Spec: SPEC_RAF_R7_LAYA_HPRC.md 2.3, 2.4; coordinator decisions 2026-10-15/16.
"""

import argparse
import json
import os
import sys
import time
from typing import Dict, List, Optional

import laya_train as lt
from laya_cv import KEEP, norm_task


def load(path: str, decision: str) -> List[Dict]:
    """Records of one decision from an export JSONL."""
    with open(path) as fh:
        return [r for r in (json.loads(l) for l in fh) if r["decision"] == decision]


def versions(recs: List[Dict]) -> set:
    """Distinct (template, export) version pairs in a record list."""
    return {(r.get("template_version"), r.get("export_version")) for r in recs}


def check(meta: Dict, dev: List[Dict], test: List[Dict], held: set) -> Optional[str]:
    """First violated guard as a message, or None when all hold."""
    want = {(meta["template_version"], meta["export_version"])}
    if versions(dev) != want or versions(test) != want:
        return "version mismatch: model %s, dev %s, test %s" % (want, versions(dev), versions(test))
    stray = {r["task"] for r in test if norm_task(r["task"]) not in held}
    if stray:
        return "test data holds tasks outside the held out list: %s" % sorted(stray)[:5]
    leak = {r["task"] for r in dev if norm_task(r["task"]) in held}
    if leak:
        return "development data holds held out tasks: %s" % sorted(leak)[:5]
    return None


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="final model dir with laya_r7_meta.json")
    ap.add_argument("--test-data", required=True, help="export JSONL of E3 recovery attempts")
    ap.add_argument("--dev-data", required=True, help="export JSONL the model was trained on")
    ap.add_argument("--test-tasks", required=True, help="E3 held out tasks, one per line")
    ap.add_argument("--out", required=True)
    ap.add_argument("--decision", default="ear_recovery_success")
    ap.add_argument("--batch", type=int, default=32)
    a = ap.parse_args(argv)

    with open(os.path.join(a.model, "laya_r7_meta.json")) as fh:
        meta = json.load(fh)
    dev, test = load(a.dev_data, a.decision), load(a.test_data, a.decision)
    with open(a.test_tasks) as fh:
        held = {norm_task(l) for l in fh if l.strip()}
    problem = check(meta, dev, test, held)
    if problem:
        sys.exit("REFUSED: " + problem)
    if lt.sha(a.dev_data) != meta.get("data_sha"):
        # Not fatal: a re-export with identical content changes nothing, but say so.
        print("note: dev data hash differs from the one recorded at training time")

    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()
    p = lt.predict(a.model, test, a.decision, a.batch)
    for r, pi in zip(test, p):
        r["laya_raw"], r["laya_cal"] = pi, lt.scaled(pi, meta["temperature"])
        r["split"] = "test"
    for r in dev:
        r["split"] = "train"  # Beta baseline fits on exactly the training tasks
    with open(os.path.join(a.out, "predictions.jsonl"), "w") as fh:
        for r in dev + test:
            fh.write(json.dumps({k: r.get(k) for k in KEEP}) + "\n")
    summary = {"model": a.model, "meta": meta, "n_test": len(test),
               "test_failures": sum(1 - r["label"] for r in test),
               "test_tasks": len({norm_task(r["task"]) for r in test}),
               "n_dev": len(dev), "seconds": round(time.time() - t0, 1),
               "scored": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with open(os.path.join(a.out, "test_summary.json"), "w") as fh:
        json.dump(summary, fh, indent=2)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
