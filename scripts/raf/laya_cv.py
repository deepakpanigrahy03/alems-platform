#!/usr/bin/env python3
"""
laya_cv.py: G3 driver. Choose settings by cross validation grouped by task,
then train once and score the held out test tasks once.

Why: settings must never be chosen by looking at the test split (that is
test set reuse), and one small calibration split can hold too few failures
to fit a temperature (the pilot had 4). Here every non test example gets an
out of fold prediction from a model that never saw its task, so settings
are compared on all non test tasks and the temperature is fitted on all
their out of fold predictions.

Steps:
1. Test tasks = --test-tasks (E3 held out list). They are not touched
   until step 4.
2. Non test tasks are split into K folds by task (seeded).
3. For each setting in the grid and each fold: train on the other folds,
   predict the held fold. Pooled out of fold predictions give one score per
   setting (log loss after temperature). Fold models are deleted afterwards.
4. Best setting: train on all non test tasks, predict test once, apply the
   temperature fitted on that setting's out of fold predictions.
5. Write predictions.jsonl in laya_eval.py format (non test rows as split
   "train", so the Beta baseline is fitted on exactly the same tasks).

Spec: SPEC_RAF_R7_LAYA_HPRC.md 2.3, 2.4; coordinator decision 2026-10-15
(model selection by grouped cross validation on non E3 tasks).
"""

import argparse
import json
import os
import random
import shutil
import sys
import time
from typing import Dict, List, Optional

import laya_eval as ev
import laya_train as lt

DEFAULT_GRID = [
    {"name": "full_e3_ls10", "epochs": 3, "label_smoothing": 0.1},
    {"name": "full_e2_ls10", "epochs": 2, "label_smoothing": 0.1},
    {"name": "full_e5_ls10", "epochs": 5, "label_smoothing": 0.1},
]


def norm_task(t: str) -> str:
    """Task key without the ledger prefix, so CSV, ledger and list names match."""
    t = t.strip()
    return t[len("bfcl_"):] if t.startswith("bfcl_") else t


def task_folds(tasks: List[str], k: int, seed: int) -> List[List[str]]:
    """K groups of tasks, seeded, sizes differing by at most one."""
    order = sorted(set(tasks))
    random.Random(seed).shuffle(order)
    k = max(2, min(k, len(order)))
    return [order[i::k] for i in range(k)]


def setting_args(base: argparse.Namespace, s: Dict) -> argparse.Namespace:
    """Training arguments for one grid setting, defaults from the command line."""
    a = argparse.Namespace(**vars(base))
    a.epochs = s.get("epochs", base.epochs)
    a.label_smoothing = s.get("label_smoothing", 0.0)
    a.freeze_encoder = s.get("freeze_encoder", False)
    a.encoder_lr = s.get("encoder_lr", base.encoder_lr)
    a.head_lr = s.get("head_lr", base.head_lr)
    return a


def write_rows(path: str, recs: List[Dict], decision: str) -> None:
    """Laya training rows for the given records."""
    with open(path, "w") as fh:
        for r in recs:
            fh.write(json.dumps(lt.laya_row(r, decision)) + "\n")


def fit_and_predict(train_recs: List[Dict], pred_recs: List[Dict], work: str,
                    a: argparse.Namespace) -> List[float]:
    """Fine tune on train_recs, return P(success) for pred_recs, delete the model."""
    os.makedirs(work, exist_ok=True)
    rows = os.path.join(work, "train_rows.jsonl")
    write_rows(rows, train_recs, a.decision)
    model_dir = os.path.join(work, "model")
    lt.train(rows, a.ckpt, model_dir, a)
    p = lt.predict(model_dir, pred_recs, a.decision, a.batch)
    if not a.keep_models:
        shutil.rmtree(model_dir, ignore_errors=True)  # about 1.6 GB per fold
    return p


def score_oof(recs: List[Dict]) -> Dict:
    """Temperature and pooled metrics of out of fold predictions."""
    ps, ys = [r["oof"] for r in recs], [r["label"] for r in recs]
    t = lt.fit_temperature(ps, ys)
    cal = [lt.scaled(p, t) for p in ps]
    res = [r for r in recs if r["is_resume"]]
    res_cal = [lt.scaled(r["oof"], t) for r in res]
    return {"temperature": t, "n": len(ys), "failures": len(ys) - sum(ys),
            "all": ev.all_metrics(cal, ys),
            "resume": ev.all_metrics(res_cal, [r["label"] for r in res]) if res else None}


def parse(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="export JSONL, may be several joined")
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--test-tasks", required=True, help="E3 held out tasks, one per line")
    ap.add_argument("--decision", default="ear_recovery_success")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--grid", default=None, help="JSON file with a list of settings")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--micro-batch", type=int, default=8)
    ap.add_argument("--grad-accum", type=int, default=2)
    ap.add_argument("--encoder-lr", type=float, default=2.5e-5)
    ap.add_argument("--head-lr", type=float, default=1e-4)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--keep-models", action="store_true")
    ap.add_argument("--with-base", action="store_true")
    return ap.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    a = parse(argv)
    os.makedirs(a.out, exist_ok=True)
    recs = [json.loads(l) for l in open(a.data)]
    recs = [r for r in recs if r["decision"] == a.decision]
    test_tasks = {norm_task(l) for l in open(a.test_tasks) if l.strip()}
    test = [r for r in recs if norm_task(r["task"]) in test_tasks]
    dev = [r for r in recs if norm_task(r["task"]) not in test_tasks]
    if not test:
        sys.exit("no example matches a test task: check task names in %s" % a.test_tasks)
    missing = test_tasks - {norm_task(r["task"]) for r in recs}
    print("test tasks listed %d, found in data %d" % (len(test_tasks), len(test_tasks) - len(missing)))
    grid = json.load(open(a.grid)) if a.grid else DEFAULT_GRID
    folds = task_folds([r["task"] for r in dev], a.folds, a.seed)
    log = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "data_sha": lt.sha(a.data),
           "n_dev": len(dev), "n_test": len(test),
           "dev_failures": sum(1 - r["label"] for r in dev),
           "test_failures": sum(1 - r["label"] for r in test),
           "folds": folds, "grid": grid, "results": {}}
    print(json.dumps({k: log[k] for k in ("n_dev", "n_test", "dev_failures", "test_failures")}))

    for s in grid:
        sa = setting_args(a, s)
        for i, fold in enumerate(folds):
            held = set(fold)
            tr = [r for r in dev if r["task"] not in held]
            ho = [r for r in dev if r["task"] in held]
            t0 = time.time()
            p = fit_and_predict(tr, ho, os.path.join(a.out, "cv", s["name"], "f%d" % i), sa)
            for r, pi in zip(ho, p):
                r.setdefault("oof_by", {})[s["name"]] = pi
            print("setting %s fold %d/%d: %d train, %d held, %.0f s"
                  % (s["name"], i + 1, len(folds), len(tr), len(ho), time.time() - t0), flush=True)
        for r in dev:
            r["oof"] = r["oof_by"][s["name"]]
        log["results"][s["name"]] = score_oof(dev)
        print("setting %s: %s" % (s["name"], json.dumps(log["results"][s["name"]]["all"])), flush=True)
        json.dump(log, open(os.path.join(a.out, "cv_summary.json"), "w"), indent=2)

    best = min(grid, key=lambda s: log["results"][s["name"]]["all"]["log_loss"])
    t = log["results"][best["name"]]["temperature"]
    log["best"] = best["name"]
    print("best setting %s, temperature %.3f; final fit on all %d dev examples"
          % (best["name"], t, len(dev)), flush=True)

    sa = setting_args(a, best)
    sa.keep_models = True
    final = os.path.join(a.out, "final")
    p = fit_and_predict(dev, test, final, sa)
    for r, pi in zip(test, p):
        r["laya_raw"] = pi
        r["laya_cal"] = lt.scaled(pi, t)
    if a.with_base:
        for r, pi in zip(test, lt.predict(a.ckpt, test, a.decision, a.batch)):
            r["laya_base"] = pi
    for r in dev:
        r["split"] = "train"  # Beta baseline fits on exactly the dev tasks
        r["oof_best"] = r["oof_by"][best["name"]]
    for r in test:
        r["split"] = "test"
    keep = ("example_id", "task", "goal_id", "attempt", "cls", "point", "depth", "cache",
            "is_resume", "label", "split", "laya_raw", "laya_cal", "laya_base", "oof_best")
    with open(os.path.join(a.out, "predictions.jsonl"), "w") as fh:
        for r in dev + test:
            fh.write(json.dumps({k: r.get(k) for k in keep}) + "\n")
    json.dump({"temperature": t, "fit_on": "out_of_fold", "setting": best["name"]},
              open(os.path.join(a.out, "calibration.json"), "w"), indent=2)
    log["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    json.dump(log, open(os.path.join(a.out, "cv_summary.json"), "w"), indent=2)
    print("done: %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
