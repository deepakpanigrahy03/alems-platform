#!/usr/bin/env python3
"""
laya_train.py: fine tune and calibrate Laya for one decision, split by task.

Steps (one run directory per call):
1. Read the export JSONL (laya_export.py) and split by task into train,
   calib and test. Test = tasks listed in --test-tasks (E3 held out tasks);
   without it, a seeded share of tasks (pilot, pipeline proof only).
   No task is ever in two splits.
2. Write Laya training rows {state, questions, expected} for train only.
3. Fine tune with laya.train.finetune, with Laya's own random calibration
   split switched off (calib_frac 0): it would mix tasks across splits.
4. Predict P(success) on calib and test; fit one temperature on the calib
   tasks (logit scaling, NLL); apply it to test.
5. Optionally predict with the base checkpoint for comparison.
6. Write predictions.jsonl (input of laya_eval.py), splits.json,
   calibration.json, run.json.

Spec: SPEC_RAF_R7_LAYA_HPRC.md 2.3, 2.4, 2.5.
"""

import argparse
import hashlib
import json
import math
import os
import random
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple

QUESTION_INSTRUCTIONS = {
    "ear_recovery_success": ("Will this recovery attempt complete the user's task "
                             "correctly, given the failure and the chosen option?"),
}
EPS = 1e-6


# ------------------------------------------------------------------ splits

def split_tasks(tasks: Sequence[str], test_tasks: Optional[Sequence[str]],
                test_frac: float, calib_frac: float, seed: int) -> Dict[str, str]:
    """
    Map every task to train, calib or test.

    Test tasks come from the given list when present (E3 held out tasks),
    else a seeded share. Calibration is a seeded share of the remaining tasks.
    """
    tasks = sorted(set(tasks))
    rng = random.Random(seed)
    if test_tasks:
        test = set(test_tasks) & set(tasks)
        rest = [t for t in tasks if t not in test]
    else:
        order = tasks[:]
        rng.shuffle(order)
        n_test = max(1, round(len(order) * test_frac))
        test, rest = set(order[:n_test]), order[n_test:]
    rest = sorted(rest)
    rng.shuffle(rest)
    n_cal = max(1, round(len(rest) * calib_frac))
    calib = set(rest[:n_cal])
    return {t: ("test" if t in test else "calib" if t in calib else "train") for t in tasks}


# --------------------------------------------------------------- rows

def question(decision: str) -> Dict:
    """The Laya question for a decision, identical at train and predict time."""
    return {decision: {"type": "noul", "instructions": QUESTION_INSTRUCTIONS[decision]}}


def laya_row(rec: Dict, decision: str) -> Dict:
    """One Laya training row; the label becomes a boolean expected answer."""
    return {"state": rec["text"], "questions": question(decision),
            "expected": {decision: bool(rec["label"])}}


# ---------------------------------------------------------- temperature

def logit(p: float) -> float:
    """Log odds of a probability, kept finite."""
    p = min(1 - EPS, max(EPS, p))
    return math.log(p / (1 - p))


def scaled(p: float, t: float) -> float:
    """Temperature scaled probability: sigmoid(logit(p) / t)."""
    return 1.0 / (1.0 + math.exp(-logit(p) / t))


def nll(ps: Sequence[float], ys: Sequence[int], t: float) -> float:
    """Mean negative log likelihood after scaling by t."""
    tot = 0.0
    for p, y in zip(ps, ys):
        q = min(1 - EPS, max(EPS, scaled(p, t)))
        tot -= math.log(q) if y else math.log(1 - q)
    return tot / len(ys)


def fit_temperature(ps: Sequence[float], ys: Sequence[int],
                    lo: float = 0.5, hi: float = 10.0) -> float:
    """
    One scalar temperature minimising NLL on calibration examples.

    Coarse log grid, then a golden section refinement; deterministic and
    dependency free. t > 1 softens overconfident outputs, t < 1 sharpens.
    """
    grid = [math.exp(math.log(lo) + i * (math.log(hi) - math.log(lo)) / 200) for i in range(201)]
    best = min(range(len(grid)), key=lambda i: nll(ps, ys, grid[i]))
    a = math.log(grid[max(0, best - 1)])
    b = math.log(grid[min(len(grid) - 1, best + 1)])
    g = (math.sqrt(5) - 1) / 2
    for _ in range(60):
        c, d = b - g * (b - a), a + g * (b - a)
        if nll(ps, ys, math.exp(c)) < nll(ps, ys, math.exp(d)):
            b = d
        else:
            a = c
    return math.exp((a + b) / 2)


# -------------------------------------------------------------- laya calls

def predict(model_dir: str, recs: Sequence[Dict], decision: str, batch: int) -> List[float]:
    """P(success) for each record from a local checkpoint."""
    import laya  # imported here so the pure functions above test without laya
    agent = laya.load(model_dir)
    out = agent.predict_batch([r["text"] for r in recs], question(decision),
                              batch_size=batch, sort_by_length=True)
    return [float(o["answers"][decision]["noul"]) for o in out]


def train(train_path: str, base_ckpt: str, model_dir: str, args) -> Dict:
    """Fine tune with Laya; its own random calibration split is switched off."""
    from laya.train import TrainConfig, finetune
    cfg = TrainConfig(epochs=args.epochs, micro_batch=args.micro_batch,
                      grad_accum=args.grad_accum, seed=args.seed,
                      encoder_lr=args.encoder_lr, head_lr=args.head_lr,
                      freeze_encoder=args.freeze_encoder,
                      label_smoothing=args.label_smoothing,
                      calib_frac=0.0)
    return finetune(train_path, base_ckpt, model_dir, cfg)


# ------------------------------------------------------------------ main

def sha(path: str) -> str:
    """Short content hash, so a run records exactly which data it saw."""
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()[:16]


def parse(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="export JSONL (laya_export.py)")
    ap.add_argument("--ckpt", required=True, help="base checkpoint directory")
    ap.add_argument("--out", required=True, help="run directory (created)")
    ap.add_argument("--decision", default="ear_recovery_success")
    ap.add_argument("--test-tasks", default=None, help="file, one task per line (E3)")
    ap.add_argument("--test-frac", type=float, default=0.25)
    ap.add_argument("--calib-frac", type=float, default=0.25)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument("--micro-batch", type=int, default=8)
    ap.add_argument("--grad-accum", type=int, default=2)
    ap.add_argument("--encoder-lr", type=float, default=2.5e-5)
    ap.add_argument("--head-lr", type=float, default=1e-4)
    ap.add_argument("--freeze-encoder", action="store_true", help="train the head only")
    ap.add_argument("--label-smoothing", type=float, default=0.0)
    ap.add_argument("--batch", type=int, default=32, help="prediction batch")
    ap.add_argument("--with-base", action="store_true", help="also score the base model")
    ap.add_argument("--dry-run", action="store_true", help="split and write rows only")
    return ap.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    a = parse(argv)
    os.makedirs(a.out, exist_ok=True)
    recs = [json.loads(l) for l in open(a.data)]
    recs = [r for r in recs if r["decision"] == a.decision]
    test_tasks = [l.strip() for l in open(a.test_tasks) if l.strip()] if a.test_tasks else None
    assign = split_tasks([r["task"] for r in recs], test_tasks, a.test_frac, a.calib_frac, a.seed)
    for r in recs:
        r["split"] = assign[r["task"]]
    split_counts = {s: {"tasks": sum(1 for v in assign.values() if v == s),
                        "examples": sum(1 for r in recs if r["split"] == s),
                        "failures": sum(1 - r["label"] for r in recs if r["split"] == s)}
                    for s in ("train", "calib", "test")}
    json.dump({"assign": assign, "counts": split_counts}, open(a.out + "/splits.json", "w"), indent=2)
    print(json.dumps(split_counts, indent=2))

    train_path = a.out + "/train_rows.jsonl"
    with open(train_path, "w") as fh:
        for r in recs:
            if r["split"] == "train":
                fh.write(json.dumps(laya_row(r, a.decision)) + "\n")
    run = {"args": vars(a), "data_sha": sha(a.data), "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if a.dry_run:
        json.dump(run, open(a.out + "/run.json", "w"), indent=2)
        return 0

    model_dir = a.out + "/model"
    t0 = time.time()
    run["finetune_summary"] = train(train_path, a.ckpt, model_dir, a)
    run["train_s"] = round(time.time() - t0, 1)

    scored = [r for r in recs if r["split"] in ("calib", "test")]
    raw = predict(model_dir, scored, a.decision, a.batch)
    for r, p in zip(scored, raw):
        r["laya_raw"] = p
    cal = [r for r in scored if r["split"] == "calib"]
    t = fit_temperature([r["laya_raw"] for r in cal], [r["label"] for r in cal])
    for r in scored:
        r["laya_cal"] = scaled(r["laya_raw"], t)
    if a.with_base:
        for r, p in zip(scored, predict(a.ckpt, scored, a.decision, a.batch)):
            r["laya_base"] = p
    json.dump({"temperature": t, "fit_on": "calib", "n": len(cal),
               "nll_before": nll([r["laya_raw"] for r in cal], [r["label"] for r in cal], 1.0),
               "nll_after": nll([r["laya_raw"] for r in cal], [r["label"] for r in cal], t)},
              open(a.out + "/calibration.json", "w"), indent=2)

    keep = ("example_id", "task", "goal_id", "attempt", "cls", "point", "depth", "cache",
            "is_resume", "label", "split", "laya_raw", "laya_cal", "laya_base")
    with open(a.out + "/predictions.jsonl", "w") as fh:
        for r in recs:
            fh.write(json.dumps({k: r.get(k) for k in keep}) + "\n")
    run["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    run["temperature"] = t
    json.dump(run, open(a.out + "/run.json", "w"), indent=2, default=str)
    print("temperature %.3f; outputs in %s" % (t, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
