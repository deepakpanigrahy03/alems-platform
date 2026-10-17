#!/usr/bin/env python3
"""
laya_cv.py (v2): G3 driver. Choose settings by cross validation grouped by
task; score out of fold; when test tasks are present, train once and score
them once.

Why: settings must never be chosen by looking at the test split (test set
reuse), and a small calibration split can hold too few failures to fit a
temperature (the pilot had 4). Every non test example gets an out of fold
(OOF) prediction from a model that never saw its task.

Two modes, chosen by the data:
  test present  test tasks (E3 held out list) are scored once, after the
                search, by a model trained on all non test tasks.
  CV only       no listed test task is in the data (E1 and E1b exclude the
                E3 tasks). The reported result is OOF: Laya and the Beta
                baseline are both scored on folds they were not fitted on.
                The temperature is fitted on the same OOF predictions it is
                applied to (one parameter; slightly optimistic, stated in
                the summary; laya_raw is reported beside it).

Spec: SPEC_RAF_R7_LAYA_HPRC.md 2.3, 2.4; coordinator decisions 2026-10-15
and 2026-10-16.
"""

import argparse
import json
import os
import random
import shutil
import sys
import time
from collections import Counter
from typing import Dict, List, Optional

import laya_eval as ev
import laya_train as lt

DEFAULT_GRID = [
    {"name": "full_e3_ls10", "epochs": 3, "label_smoothing": 0.1},
    {"name": "full_e2_ls10", "epochs": 2, "label_smoothing": 0.1},
    {"name": "full_e5_ls10", "epochs": 5, "label_smoothing": 0.1},
]
KEEP = ("example_id", "source", "task", "goal_id", "attempt", "cls", "cls_plan", "point", "depth", "cache",
        "is_resume", "label", "split", "laya_raw", "laya_cal", "laya_base", "beta")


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


def counts_table(recs: List[Dict]) -> Dict[str, Dict[str, int]]:
    """Examples, passes and failures per option (depth_cache) and in total."""
    out: Dict[str, Dict[str, int]] = {}
    for key in sorted({"%s_%s" % (r["depth"], r["cache"]) for r in recs}) + ["ALL"]:
        sub = [r for r in recs if key == "ALL" or "%s_%s" % (r["depth"], r["cache"]) == key]
        out[key] = {"n": len(sub), "pass": sum(r["label"] for r in sub),
                    "fail": sum(1 - r["label"] for r in sub)}
    return out


def setting_args(base: argparse.Namespace, s: Dict) -> argparse.Namespace:
    """Training arguments for one grid setting, defaults from the command line."""
    a = argparse.Namespace(**vars(base))
    a.epochs = s.get("epochs", base.epochs)
    a.label_smoothing = s.get("label_smoothing", 0.0)
    a.freeze_encoder = s.get("freeze_encoder", False)
    a.encoder_lr = s.get("encoder_lr", base.encoder_lr)
    a.head_lr = s.get("head_lr", base.head_lr)
    return a


def fit_and_predict(train_recs: List[Dict], pred_recs: List[Dict], work: str,
                    a: argparse.Namespace, keep: bool) -> List[float]:
    """Fine tune on train_recs, return P(success) for pred_recs."""
    os.makedirs(work, exist_ok=True)
    rows = os.path.join(work, "train_rows.jsonl")
    with open(rows, "w") as fh:
        for r in train_recs:
            fh.write(json.dumps(lt.laya_row(r, a.decision)) + "\n")
    model_dir = os.path.join(work, "model")
    lt.train(rows, a.ckpt, model_dir, a)
    p = lt.predict(model_dir, pred_recs, a.decision, a.batch) if pred_recs else []
    if not keep:
        shutil.rmtree(model_dir, ignore_errors=True)  # about 1.6 GB per fold
    return p


def score(recs: List[Dict], key: str) -> Dict:
    """Temperature and pooled metrics of one OOF prediction column."""
    ps, ys = [r[key] for r in recs], [r["label"] for r in recs]
    t = lt.fit_temperature(ps, ys)
    res = [r for r in recs if r["is_resume"]]
    return {"temperature": t, "n": len(ys), "failures": len(ys) - sum(ys),
            "all": ev.all_metrics([lt.scaled(p, t) for p in ps], ys),
            "resume": ev.all_metrics([lt.scaled(r[key], t) for r in res],
                                     [r["label"] for r in res]) if res else None}


def parse(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="export JSONL (sources may be concatenated)")
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--test-tasks", default=None, help="E3 held out tasks, one per line")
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
    ap.add_argument("--no-final", action="store_true", help="skip the final model on all dev tasks")
    ap.add_argument("--with-base", action="store_true", help="also score the base model on test")
    return ap.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    a = parse(argv)
    os.makedirs(a.out, exist_ok=True)
    recs = [json.loads(l) for l in open(a.data)]
    recs = [r for r in recs if r["decision"] == a.decision]
    versions = {(r.get("template_version"), r.get("export_version")) for r in recs}
    if len(versions) != 1:
        sys.exit("mixed template or export versions in %s: %s" % (a.data, sorted(map(str, versions))))
    template_version, export_version = versions.pop()
    listed = {norm_task(l) for l in open(a.test_tasks) if l.strip()} if a.test_tasks else set()
    found = listed & {norm_task(r["task"]) for r in recs}
    test = [r for r in recs if norm_task(r["task"]) in listed]
    dev = [r for r in recs if norm_task(r["task"]) not in listed]
    mode = "test" if test else "cv_only"
    grid = json.load(open(a.grid)) if a.grid else DEFAULT_GRID
    folds = task_folds([norm_task(r["task"]) for r in dev], a.folds, a.seed)
    log = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "data_sha": lt.sha(a.data),
           "template_version": template_version, "export_version": export_version,
           "mode": mode, "test_tasks_listed": len(listed), "test_tasks_in_data": len(found),
           "dev_tasks": len({norm_task(r["task"]) for r in dev}),
           "counts_dev": counts_table(dev), "counts_test": counts_table(test) if test else None,
           "sources": dict(Counter(r.get("source", "?") for r in recs)),
           "folds": folds, "grid": grid, "results": {}}
    print(json.dumps({k: log[k] for k in ("mode", "test_tasks_listed", "test_tasks_in_data",
                                          "dev_tasks", "sources", "counts_dev")}, indent=1), flush=True)

    # Beta baseline out of fold: per fold, fitted on the other folds only.
    for fold in folds:
        held = set(fold)
        counts = ev.fit_beta([r for r in dev if norm_task(r["task"]) not in held])
        for r in dev:
            if norm_task(r["task"]) in held:
                r["beta_oof"] = ev.beta_p(r, counts)

    for s in grid:
        sa = setting_args(a, s)
        for i, fold in enumerate(folds):
            held = set(fold)
            tr = [r for r in dev if norm_task(r["task"]) not in held]
            ho = [r for r in dev if norm_task(r["task"]) in held]
            t0 = time.time()
            p = fit_and_predict(tr, ho, os.path.join(a.out, "cv", s["name"], "f%d" % i), sa, False)
            for r, pi in zip(ho, p):
                r.setdefault("oof_by", {})[s["name"]] = pi
            print("setting %s fold %d/%d: %d train, %d held, %.0f s"
                  % (s["name"], i + 1, len(folds), len(tr), len(ho), time.time() - t0), flush=True)
        for r in dev:
            r["oof_cur"] = r["oof_by"][s["name"]]
        log["results"][s["name"]] = score(dev, "oof_cur")
        print("setting %s: %s" % (s["name"], json.dumps(log["results"][s["name"]]["all"])), flush=True)
        json.dump(log, open(os.path.join(a.out, "cv_summary.json"), "w"), indent=2)

    best = min(grid, key=lambda s: log["results"][s["name"]]["all"]["log_loss"])
    t = log["results"][best["name"]]["temperature"]
    log["best"], log["temperature"] = best["name"], t
    log["temperature_note"] = ("fitted on the OOF predictions it is applied to in cv_only mode; "
                               "laya_raw is reported unscaled")
    print("best setting %s, temperature %.3f" % (best["name"], t), flush=True)

    if not a.no_final:
        sa = setting_args(a, best)
        p = fit_and_predict(dev, test, os.path.join(a.out, "final"), sa, True)
        for r, pi in zip(test, p):
            r["laya_raw"], r["laya_cal"] = pi, lt.scaled(pi, t)
        if test and a.with_base:
            for r, pi in zip(test, lt.predict(a.ckpt, test, a.decision, a.batch)):
                r["laya_base"] = pi
        log["final_model"] = os.path.join(a.out, "final", "model")
        # The served checkpoint carries the contract it was trained under; G4 checks
        # it against alems_plugin_laya.TEMPLATE_VERSION before serving.
        meta = {"decision": a.decision, "template_version": template_version,
                "export_version": export_version, "temperature": t, "setting": best["name"],
                "data_sha": log["data_sha"], "trained": time.strftime("%Y-%m-%dT%H:%M:%S")}
        json.dump(meta, open(os.path.join(log["final_model"], "laya_r7_meta.json"), "w"), indent=2)

    if mode == "test":
        for r in dev:
            r["split"] = "train"  # Beta baseline fits on exactly the dev tasks
        for r in test:
            r["split"] = "test"
        rows = dev + test
    else:
        for r in dev:  # every dev row is scored out of fold
            r["split"] = "test"
            r["laya_raw"] = r["oof_by"][best["name"]]
            r["laya_cal"] = lt.scaled(r["laya_raw"], t)
            r["beta"] = r["beta_oof"]
        rows = dev
    with open(os.path.join(a.out, "predictions.jsonl"), "w") as fh:
        for r in rows:
            fh.write(json.dumps({k: r.get(k) for k in KEEP}) + "\n")
    json.dump({"temperature": t, "fit_on": "out_of_fold", "setting": best["name"]},
              open(os.path.join(a.out, "calibration.json"), "w"), indent=2)
    log["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    json.dump(log, open(os.path.join(a.out, "cv_summary.json"), "w"), indent=2)
    print("done (%s): %s" % (mode, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
