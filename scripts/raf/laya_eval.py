#!/usr/bin/env python3
"""
laya_eval.py: metrics for the ear_recovery_success estimator.

Reads predictions.jsonl written by laya_train.py (one row per example with
split, label and the probability of each method) and reports, on the test
split, for every method and for two subsets (all, resume):
accuracy at 0.5, Brier, ECE (10 equal width bins), AUROC, log loss, each
with a 95 percent bootstrap interval resampled by task (tasks are the unit
of the split, so they are the unit of the resampling).

Methods:
  laya_cal   fine tuned Laya after our temperature (the method under test)
  laya_raw   fine tuned Laya before our temperature
  laya_base  base checkpoint, no fine tuning (if predicted)
  beta       class level Beta baseline: P(success) per (class, depth, cache)
             from train plus calibration labels, prior 1 success in 2 trials
             (R5 2.2), backing off to (depth, cache) and then global.

Claim gate (coordinator, Oct 15): at least 30 failures in the test split;
below that the numbers are reported with intervals and no claim is made.

Spec: SPEC_RAF_R7_LAYA_HPRC.md 2.4; coordinator decisions of 2026-10-15.
"""

import argparse
import json
import math
import random
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Tuple

ECE_BINS = 10
BOOT = 1000
MIN_TEST_FAILURES = 30
EPS = 1e-6
METHODS = ("laya_cal", "laya_raw", "laya_base", "beta")
# Classes whose damage stays in the agent context (coordinator, Oct 17); the
# laya_p entry rule is judged on these pooled. Override with --contaminating.
CONTAMINATING = ("wrong_model_step", "silent_tool_output")


# ------------------------------------------------------------------ metrics

def clip(p: float) -> float:
    """Keep a probability away from 0 and 1 so log loss stays finite."""
    return min(1.0 - EPS, max(EPS, p))


def brier(p: Sequence[float], y: Sequence[int]) -> float:
    """Mean squared error of the probability against the 0 or 1 label."""
    return sum((pi - yi) ** 2 for pi, yi in zip(p, y)) / len(y)


def log_loss(p: Sequence[float], y: Sequence[int]) -> float:
    """Mean negative log likelihood of the labels."""
    return -sum(math.log(clip(pi)) if yi else math.log(1 - clip(pi))
                for pi, yi in zip(p, y)) / len(y)


def accuracy(p: Sequence[float], y: Sequence[int]) -> float:
    """Share of examples where p >= 0.5 matches the label."""
    return sum(int((pi >= 0.5) == bool(yi)) for pi, yi in zip(p, y)) / len(y)


def ece(p: Sequence[float], y: Sequence[int], bins: int = ECE_BINS) -> float:
    """
    Expected calibration error of P(success), equal width bins on [0, 1].

    In each bin, the gap between the mean predicted probability and the
    observed success rate, weighted by the bin's share of examples.
    """
    total, n = 0.0, len(y)
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, pi in enumerate(p)
               if (lo <= pi < hi) or (b == bins - 1 and pi == 1.0)]
        if idx:
            gap = abs(sum(p[i] for i in idx) / len(idx) - sum(y[i] for i in idx) / len(idx))
            total += gap * len(idx) / n
    return total


def auroc(p: Sequence[float], y: Sequence[int]) -> Optional[float]:
    """
    Area under the ROC curve by ranks (ties get their mean rank).

    Returns None when only one class is present: AUROC is undefined then.
    """
    pos = sum(y)
    neg = len(y) - pos
    if pos == 0 or neg == 0:
        return None
    order = sorted(range(len(p)), key=lambda i: p[i])
    ranks = [0.0] * len(p)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and p[order[j + 1]] == p[order[i]]:
            j += 1
        mean_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = mean_rank
        i = j + 1
    rank_pos = sum(r for r, yi in zip(ranks, y) if yi)
    return (rank_pos - pos * (pos + 1) / 2.0) / (pos * neg)


def all_metrics(p: Sequence[float], y: Sequence[int]) -> Dict[str, Optional[float]]:
    """Every point metric for one method on one subset."""
    return {"accuracy": accuracy(p, y), "brier": brier(p, y), "ece": ece(p, y),
            "auroc": auroc(p, y), "log_loss": log_loss(p, y)}


def reliability(p: Sequence[float], y: Sequence[int], bins: int = ECE_BINS) -> List[Dict]:
    """Per bin mean prediction, success rate and count (calibration plot data)."""
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, pi in enumerate(p)
               if (lo <= pi < hi) or (b == bins - 1 and pi == 1.0)]
        out.append({"bin": [round(lo, 2), round(hi, 2)], "n": len(idx),
                    "mean_p": round(sum(p[i] for i in idx) / len(idx), 4) if idx else None,
                    "rate": round(sum(y[i] for i in idx) / len(idx), 4) if idx else None})
    return out


def brier_diff_ci(rows: List[Dict], a: str, b: str, seed: int, boot: int = BOOT) -> Dict:
    """
    Brier(a) minus Brier(b) with a 95 percent interval, resampling whole tasks.

    Negative means a is better. "a better than b" requires the whole interval
    below zero; both methods are scored on the same resampled rows (paired).
    """
    by_task = defaultdict(list)
    for r in rows:
        by_task[r["task"]].append(r)
    tasks = sorted(by_task)
    rng = random.Random(seed)

    def diff(rs):
        y = [r["label"] for r in rs]
        return brier([r[a] for r in rs], y) - brier([r[b] for r in rs], y)

    draws = sorted(diff([r for t in (rng.choice(tasks) for _ in tasks) for r in by_task[t]])
                   for _ in range(boot))
    lo, hi = draws[int(0.025 * (boot - 1))], draws[int(0.975 * (boot - 1))]
    return {"point": round(diff(rows), 4), "ci95": [round(lo, 4), round(hi, 4)],
            "a_better": hi < 0, "tasks": len(tasks)}


def bootstrap_ci(rows: List[Dict], key: str, seed: int, boot: int = BOOT) -> Dict[str, List]:
    """
    95 percent intervals by resampling whole tasks with replacement.

    Rows of one task move together, matching how the split was drawn.
    """
    by_task = defaultdict(list)
    for r in rows:
        by_task[r["task"]].append(r)
    tasks = sorted(by_task)
    rng = random.Random(seed)
    draws = defaultdict(list)
    for _ in range(boot):
        sample = [r for t in (rng.choice(tasks) for _ in tasks) for r in by_task[t]]
        m = all_metrics([r[key] for r in sample], [r["label"] for r in sample])
        for name, v in m.items():
            if v is not None:
                draws[name].append(v)
    ci = {}
    for name, vals in draws.items():
        vals.sort()
        ci[name] = [round(vals[int(0.025 * (len(vals) - 1))], 4),
                    round(vals[int(0.975 * (len(vals) - 1))], 4)]
    return ci


# ------------------------------------------------------------ Beta baseline

def beta_keys(r: Dict) -> List[Tuple]:
    """Back off order: (class, depth, cache), then (depth, cache), then global."""
    return [("c", r["cls"], r["depth"], r["cache"]), ("o", r["depth"], r["cache"]), ("g",)]


def fit_beta(rows: Sequence[Dict]) -> Dict[Tuple, Tuple[int, int]]:
    """Successes and trials per back off key, from labelled fitting rows."""
    counts = defaultdict(lambda: [0, 0])
    for r in rows:
        for k in beta_keys(r):
            counts[k][0] += r["label"]
            counts[k][1] += 1
    return {k: (s, n) for k, (s, n) in counts.items()}


def beta_p(r: Dict, counts: Dict[Tuple, Tuple[int, int]]) -> float:
    """
    Posterior mean (s + 1) / (n + 2): prior of 1 success in 2 trials.

    Uses the most specific key that has data; the global key always does.
    """
    for k in beta_keys(r):
        if k in counts:
            s, n = counts[k]
            return (s + 1.0) / (n + 2.0)
    return 0.5


# ----------------------------------------------------------------- report

def plan_cls(r: Dict) -> str:
    """
    Experiment class for reporting (wrong_model_step, silent_tool_output, ...).

    Reporting only: the observable class ("cls", e.g. silent_detected) is what
    Beta and Laya see; several plan classes can share one observable class.
    """
    return r.get("cls_plan") or r["cls"]


def evaluate(rows: List[Dict], seed: int, oof: bool = False,
             contaminating: Sequence[str] = CONTAMINATING) -> Dict:
    """Metrics per method and subset on the test split, plus the claim gate."""
    counts = fit_beta([r for r in rows if r["split"] in ("train", "calib")])
    for r in rows:
        if r.get("beta") is None:  # laya_cv cv_only mode supplies out of fold Beta
            r["beta"] = beta_p(r, counts)
    test = [r for r in rows if r["split"] == "test"]
    subsets = {"all": test, "resume": [r for r in test if r["is_resume"]],
               "contaminating": [r for r in test if plan_cls(r) in contaminating]}
    for c in sorted({plan_cls(r) for r in test}):
        subsets["class:" + c] = [r for r in test if plan_cls(r) == c]
    out = {"n_test": len(test), "n_test_failures": sum(1 - r["label"] for r in test),
           "min_test_failures": MIN_TEST_FAILURES, "subsets": {}}
    out["oof"] = oof
    # Claims are made only on the E3 held out test split, never on out of fold results.
    out["claim_allowed"] = (not oof) and out["n_test_failures"] >= MIN_TEST_FAILURES
    for name, sub in subsets.items():
        block = {"n": len(sub), "n_pos": sum(r["label"] for r in sub),
                 "n_neg": sum(1 - r["label"] for r in sub), "methods": {}}
        for m in METHODS:
            if not sub or any(r.get(m) is None for r in sub):
                continue
            p, y = [r[m] for r in sub], [r["label"] for r in sub]
            block["methods"][m] = {
                "point": {k: (round(v, 4) if v is not None else None)
                          for k, v in all_metrics(p, y).items()},
                "ci95": bootstrap_ci(sub, m, seed),
                "reliability": reliability(p, y),
            }
        if sub and all(r.get("laya_cal") is not None for r in sub):
            block["laya_cal_minus_beta_brier"] = brier_diff_ci(sub, "laya_cal", "beta", seed)
        out["subsets"][name] = block
    gate = out["subsets"].get("contaminating", {}).get("laya_cal_minus_beta_brier")
    out["contaminating_classes"] = list(contaminating)
    out["laya_better_on_contaminating"] = bool(gate and gate["a_better"])
    return out


def markdown(res: Dict, meta: Dict) -> str:
    """Report section for LAYA_REPORT.md."""
    if res.get("oof"):
        head = ("Out of fold examples %d, failures %d. Development result grouped by task, "
                "not the E3 test: no claim." % (res["n_test"], res["n_test_failures"]))
    else:
        head = "Test examples %d, failures %d (claim needs at least %d): claim %s." % (
            res["n_test"], res["n_test_failures"], res["min_test_failures"],
            "allowed" if res["claim_allowed"] else "NOT allowed, intervals only")
    lines = ["## Laya evaluation: %s" % meta.get("run", ""), "", head,
             "Laya better than Beta on contaminating classes (%s): %s." % (
                 ", ".join(res.get("contaminating_classes", [])),
                 "YES" if res.get("laya_better_on_contaminating") else "NO"), ""]
    for name, block in res["subsets"].items():
        lines += ["### Subset %s (n %d, pass %d, fail %d)" % (
            name, block["n"], block["n_pos"], block["n_neg"]), "",
            "| method | accuracy | Brier | ECE | AUROC | log loss |", "|---|---|---|---|---|---|"]
        for m, v in block["methods"].items():
            cells = []
            for k in ("accuracy", "brier", "ece", "auroc", "log_loss"):
                pt, ci = v["point"].get(k), v["ci95"].get(k)
                cells.append("n/a" if pt is None else
                             "%.3f [%.3f, %.3f]" % (pt, ci[0], ci[1]) if ci else "%.3f" % pt)
            lines.append("| %s | %s |" % (m, " | ".join(cells)))
        d = block.get("laya_cal_minus_beta_brier")
        if d:
            lines.append("")
            lines.append("Brier Laya minus Beta: %.4f [%.4f, %.4f] over %d tasks: %s." % (
                d["point"], d["ci95"][0], d["ci95"][1], d["tasks"],
                "Laya better" if d["a_better"] else "not better"))
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    """Read predictions, evaluate, write metrics.json and report.md."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--pred", required=True, help="predictions.jsonl from laya_train.py")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--run", default="")
    ap.add_argument("--oof", action="store_true", help="rows are out of fold, not the E3 test")
    ap.add_argument("--contaminating", default=",".join(CONTAMINATING))
    a = ap.parse_args(argv)
    rows = [json.loads(l) for l in open(a.pred)]
    res = evaluate(rows, a.seed, a.oof, [c for c in a.contaminating.split(",") if c])
    res["run"] = a.run
    with open("%s/metrics.json" % a.out, "w") as fh:
        json.dump(res, fh, indent=2)
    md = markdown(res, {"run": a.run})
    with open("%s/report.md" % a.out, "w") as fh:
        fh.write(md + "\n")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
