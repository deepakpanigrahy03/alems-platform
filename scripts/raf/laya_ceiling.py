#!/usr/bin/env python3
"""
laya_ceiling.py: how predictable is recovery success at all? (step A, CPU only)

Compares the Beta baseline with oracles that are allowed to know the task.
An oracle is not a deployable model: it uses labels of other attempts on the
same task, which a real controller never has for an unseen task. It bounds
what any model that reads the task (Laya included) could gain over Beta.

Methods (each row scored without its own label):
  beta         (s+1)/(n+2) on (cls, depth, cache), back off to (depth, cache)
               and global, fitted out of fold by task (as in rounds 2 and 3)
  task         success rate of the row's task, leave one row out
  task_cell    rate of the same task, cls, depth and cache, leave one row out,
               backing off to task; captures repeat consistency
Each oracle is also blended with beta (half and half on the logit scale) so
an oracle that is noisy alone still shows any headroom it carries.

Repeat test: rows with the same (task, cls, depth, cache) are repeats of one
setup. If outcomes were coin flips at the cell rate, pure groups (all pass or
all fail) would occur at the rate of a permutation that shuffles labels across
tasks within each (cls, depth, cache). More pure groups than that means the
task matters; about the same means the outcome is noise beyond class and
option.

Reads any export JSONL with task, cls, depth, cache, label (laya_r3.jsonl).
"""

import argparse
import json
import math
import random
import sys
from collections import defaultdict
from typing import Dict, List, Optional

import laya_cv as cv
import laya_eval as ev


def rate(s: float, n: float) -> float:
    return (s + 1.0) / (n + 2.0)


def logit(p: float) -> float:
    p = min(1 - 1e-6, max(1e-6, p))
    return math.log(p / (1 - p))


def blend(a: float, b: float) -> float:
    return 1 / (1 + math.exp(-(0.5 * logit(a) + 0.5 * logit(b))))


def add_beta_oof(rows: List[Dict], folds: List[List[str]]) -> None:
    for fold in folds:
        held = set(fold)
        counts = ev.fit_beta([r for r in rows if cv.norm_task(r["task"]) not in held])
        for r in rows:
            if cv.norm_task(r["task"]) in held:
                r["beta"] = ev.beta_p(r, counts)


def add_oracles(rows: List[Dict]) -> None:
    task = defaultdict(lambda: [0, 0])
    cell = defaultdict(lambda: [0, 0])
    for r in rows:
        t = cv.norm_task(r["task"])
        task[t][0] += r["label"]
        task[t][1] += 1
        c = (t, r["cls"], r["depth"], r["cache"])
        cell[c][0] += r["label"]
        cell[c][1] += 1
    for r in rows:
        t = cv.norm_task(r["task"])
        s, n = task[t]
        r["oracle_task"] = rate(s - r["label"], n - 1)
        s2, n2 = cell[(t, r["cls"], r["depth"], r["cache"])]
        r["oracle_cell"] = rate(s2 - r["label"], n2 - 1) if n2 > 1 else r["oracle_task"]
        r["blend_task"] = blend(r["beta"], r["oracle_task"])
        r["blend_cell"] = blend(r["beta"], r["oracle_cell"])


def pure_fraction(rows: List[Dict], key: str = "label") -> Dict:
    groups = defaultdict(list)
    for r in rows:
        groups[(cv.norm_task(r["task"]), r["cls"], r["depth"], r["cache"])].append(r[key])
    multi = [g for g in groups.values() if len(g) >= 2]
    pure = sum(1 for g in multi if len(set(g)) == 1)
    return {"groups": len(multi), "pure": pure, "frac": pure / len(multi) if multi else None}


def repeat_test(rows: List[Dict], perms: int, seed: int) -> Dict:
    obs = pure_fraction(rows)
    by_cell = defaultdict(list)
    for r in rows:
        by_cell[(r["cls"], r["depth"], r["cache"])].append(r)
    rng = random.Random(seed)
    null = []
    for _ in range(perms):
        sh = []
        for rs in by_cell.values():
            labs = [r["label"] for r in rs]
            rng.shuffle(labs)
            sh += [dict(r, perm=l) for r, l in zip(rs, labs)]
        null.append(pure_fraction(sh, "perm")["frac"])
    null.sort()
    p = (1 + sum(1 for x in null if x >= obs["frac"])) / (perms + 1)
    return {"observed": obs, "null_mean": sum(null) / len(null),
            "null_ci95": [null[int(0.025 * (perms - 1))], null[int(0.975 * (perms - 1))]],
            "p_value": p}


METHODS = ("beta", "oracle_task", "oracle_cell", "blend_task", "blend_cell")


def table(rows: List[Dict], seed: int) -> List[str]:
    y = [r["label"] for r in rows]
    out = ["| method | Brier | AUROC | log loss | Brier minus beta [95% CI] |", "|---|---|---|---|---|"]
    for m in METHODS:
        p = [r[m] for r in rows]
        met = ev.all_metrics(p, y)
        d = "" if m == "beta" else "%.4f [%.4f, %.4f]" % (
            lambda x: (x["point"], x["ci95"][0], x["ci95"][1]))(ev.brier_diff_ci(rows, m, "beta", seed))
        au = met["auroc"]
        out.append("| %s | %.4f | %s | %.4f | %s |" % (m, met["brier"], "n/a" if au is None else "%.3f" % au,
                                                      met["log_loss"], d))
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True, help="report markdown path")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--perms", type=int, default=2000)
    a = ap.parse_args(argv)
    rows = [json.loads(l) for l in open(a.data) if l.strip()]
    folds = cv.task_folds([cv.norm_task(r["task"]) for r in rows], a.folds, a.seed)
    add_beta_oof(rows, folds)
    add_oracles(rows)
    rep = repeat_test(rows, a.perms, a.seed)
    lines = ["# Predictability ceiling: recovery success", "",
             "Rows %d, failures %d, tasks %d. Oracles use other attempts of the same task: an upper bound, "
             "not a deployable model." % (len(rows), sum(1 - r["label"] for r in rows),
                                          len({cv.norm_task(r["task"]) for r in rows})), ""]
    pools = {"all": rows, "resume": [r for r in rows if r.get("is_resume")],
             "contaminating": [r for r in rows if ev.plan_cls(r) in ev.CONTAMINATING]}
    for name, sub in pools.items():
        if sub:
            lines += ["## Pool %s (n %d, fail %d)" % (name, len(sub), sum(1 - r["label"] for r in sub)), ""]
            lines += table(sub, 7) + [""]
    o = rep["observed"]
    lines += ["## Repeat test", "",
              "Setups with at least 2 attempts: %d. Pure (all pass or all fail): %d (%.3f)." % (
                  o["groups"], o["pure"], o["frac"]),
              "Expected if outcomes were coin flips at the class and option rate: %.3f [%.3f, %.3f]; "
              "p = %.4f." % (rep["null_mean"], rep["null_ci95"][0], rep["null_ci95"][1], rep["p_value"]), ""]
    md = "\n".join(lines)
    open(a.out, "w").write(md + "\n")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
