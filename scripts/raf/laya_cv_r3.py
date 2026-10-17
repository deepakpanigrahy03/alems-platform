#!/usr/bin/env python3
"""
laya_cv_r3.py: round 3 driver (offline research only, preregistered Oct 17).

Protocol, fixed before any run:
  data      the r3 export (laya_export_r3.py) of the same 2167 round 2
            examples; the run stops if the count differs (--expect-n) or the
            task folds differ from round 2 (--r2-summary).
  folds     5, grouped by task, seed 0: identical to round 2.
  prior     Beta (s + 1) / (n + 2) on (cls, depth, cache), backing off to
            (depth, cache) and global (laya_eval.fit_beta, as in round 2).
            Held out rows: Beta from the other outer folds. Training rows:
            Beta from an inner 5 fold split of the training tasks, so no row
            ever sees a prior fitted on its own label.
  text      state at the failure point plus the prior line (render); no task
            id, point, checker output or plan class; the run stops if one
            appears.
  model     one setting: full fine tune, 3 epochs, label smoothing 0.1.
  stack     final p = sigmoid(a logit(beta) + b logit(laya) + c), with a, b,
            c fitted only on the other folds' out of fold rows (cross
            fitting). If Laya adds nothing, b goes to 0 and p tends to Beta.
  verdict   WIN when Brier(Laya minus Beta) has its 95 percent interval below
            0 on the all pool and no pool has its interval above 0.
  control   --shuffle-trajectory permutes the trajectory fields (user turn,
            tool replies, error, calls done, context tokens) across rows
            inside each fold, separately in train and held out; class,
            option and prior stay. A win that survives this is leakage.
"""

import argparse
import json
import math
import os
import random
import shutil
import sys
import time
from typing import Dict, List, Optional, Sequence

import laya_cv as cv
import laya_eval as ev
import laya_train as lt

SETTING = {"name": "r3_full_e3_ls10", "epochs": 3, "label_smoothing": 0.1}
TRAJ = ("user_turn", "tool_replies", "error", "calls_done", "context_tokens", "last_call")
USER_CHARS, TOOL_LAST, TOOL_OLDER, ERR_CHARS, CALL_CHARS = 600, 500, 200, 200, 300
AMENDMENT = ("Preregistration amendment, Oct 17 13:35 (approved before any round 3 result): "
             "input adds the last tool call before the decision (name and arguments, last 300 chars) "
             "from the same pre decision prompt; ablation with and without it; shuffle test with it.")
INNER_FOLDS, INNER_SEED = 5, 1


def tail(s: str, n: int) -> str:
    """Last n characters of s on one line (whitespace collapsed)."""
    s = " ".join((s or "").split())
    return s[-n:]


def render(r: Dict, prior: float, decision: str = "ear_recovery_success", with_call: bool = True) -> str:
    """Round 3 text: header, prior, counters, user turn, last call, last 3 tool replies, error."""
    lines = ["decision: %s" % decision,
             "class: %s | option: %s,%s | attempt: %s" % (r["cls"], r["depth"], r["cache"], r["attempt"]),
             "prior: %.2f" % prior,
             "calls_done: %d | context_tokens: %d" % (int(r.get("calls_done") or 0),
                                                      int(r.get("context_tokens") or 0)),
             "user: %s" % tail(r.get("user_turn", ""), USER_CHARS)]
    if with_call:
        lines.append("call: %s" % tail(r.get("last_call", ""), CALL_CHARS))
    tools = list(r.get("tool_replies") or [])
    for i, t in enumerate(tools):
        last = i == len(tools) - 1
        lines.append("tool[%d]: %s" % (i - len(tools), tail(t, TOOL_LAST if last else TOOL_OLDER)))
    lines.append("error: %s" % tail(r.get("error", ""), ERR_CHARS))
    return "\n".join(lines)


def forbidden(r: Dict, text: str) -> List[str]:
    """Forbidden content found in a rendered text (must be empty)."""
    bad = []
    for name in {r.get("task") or "", cv.norm_task(r.get("task") or "")}:
        if name and name in text:
            bad.append("task id")
    if "persistent_" in text:
        bad.append("persistent_")
    if "point:" in text:
        bad.append("point")
    plan = r.get("cls_plan")
    if plan and plan != r["cls"] and plan in text:
        bad.append("plan class")
    return bad


def outer_beta(rows: List[Dict], held: set) -> None:
    """Held out rows get Beta fitted on all other tasks of rows."""
    counts = ev.fit_beta([r for r in rows if cv.norm_task(r["task"]) not in held])
    for r in rows:
        if cv.norm_task(r["task"]) in held:
            r["beta_oof"] = ev.beta_p(r, counts)


def inner_beta(train: List[Dict]) -> Dict[str, float]:
    """Beta for training rows from an inner task split; keyed by example_id."""
    out: Dict[str, float] = {}
    for fold in cv.task_folds([cv.norm_task(r["task"]) for r in train], INNER_FOLDS, INNER_SEED):
        held = set(fold)
        counts = ev.fit_beta([r for r in train if cv.norm_task(r["task"]) not in held])
        for r in train:
            if cv.norm_task(r["task"]) in held:
                out[r["example_id"]] = ev.beta_p(r, counts)
    return out


def shuffle_traj(rows: List[Dict], seed: int) -> List[Dict]:
    """Copies of rows with trajectory fields permuted across rows."""
    bundles = [{k: r.get(k) for k in TRAJ} for r in rows]
    random.Random(seed).shuffle(bundles)
    return [dict(r, **b) for r, b in zip(rows, bundles)]


def logit(p: float) -> float:
    p = min(1 - 1e-6, max(1e-6, p))
    return math.log(p / (1 - p))


def fit_stack(x: Sequence[Sequence[float]], y: Sequence[int], ridge: float = 1e-3,
              iters: int = 50) -> List[float]:
    """Logistic regression w on [x1, x2, 1] by Newton steps, light ridge on slopes."""
    w = [1.0, 0.0, 0.0]
    for _ in range(iters):
        g = [0.0, 0.0, 0.0]
        h = [[0.0] * 3 for _ in range(3)]
        for xi, yi in zip(x, y):
            f = [xi[0], xi[1], 1.0]
            z = sum(a * b for a, b in zip(w, f))
            p = 1 / (1 + math.exp(-max(-30, min(30, z))))
            for i in range(3):
                g[i] += (p - yi) * f[i]
                for j in range(3):
                    h[i][j] += p * (1 - p) * f[i] * f[j]
        for i in range(2):
            g[i] += ridge * w[i]
            h[i][i] += ridge
        step = solve3(h, g)
        w = [a - b for a, b in zip(w, step)]
        if max(abs(s) for s in step) < 1e-8:
            break
    return w


def solve3(a: List[List[float]], b: List[float]) -> List[float]:
    """Solve a 3 by 3 linear system (Gaussian elimination with pivoting)."""
    m = [row[:] + [bi] for row, bi in zip(a, b)]
    for c in range(3):
        piv = max(range(c, 3), key=lambda r: abs(m[r][c]))
        m[c], m[piv] = m[piv], m[c]
        if abs(m[c][c]) < 1e-12:
            m[c][c] = 1e-12
        for r in range(3):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [m[i][3] / m[i][i] for i in range(3)]


def stack_apply(w: Sequence[float], beta: float, laya: float) -> float:
    z = w[0] * logit(beta) + w[1] * logit(laya) + w[2]
    return 1 / (1 + math.exp(-max(-30, min(30, z))))


def cross_fit_stack(rows: List[Dict], folds: List[List[str]]) -> List[Dict]:
    """laya_cal for each fold from a stack fitted on the other folds' OOF rows."""
    weights = []
    for i, fold in enumerate(folds):
        held = set(fold)
        fit = [r for r in rows if cv.norm_task(r["task"]) not in held]
        w = fit_stack([(logit(r["beta_oof"]), logit(r["laya_raw"])) for r in fit], [r["label"] for r in fit])
        # Same stack without Laya: recalibrated Beta. Any gain the stack gives
        # Beta alone is credited to Beta, not to Laya.
        wb = fit_stack([(logit(r["beta_oof"]), 0.0) for r in fit], [r["label"] for r in fit])
        weights.append({"fold": i, "a_beta": w[0], "b_laya": w[1], "c": w[2],
                        "recal_a": wb[0], "recal_c": wb[2]})
        for r in rows:
            if cv.norm_task(r["task"]) in held:
                r["laya_cal"] = stack_apply(w, r["beta_oof"], r["laya_raw"])
                r["beta_recal"] = stack_apply(wb, r["beta_oof"], 0.5)
    return weights


def verdict(res: Dict) -> Dict:
    """Preregistered rule: all pool CI below 0 and no pool CI above 0."""
    all_d = res["subsets"]["all"].get("laya_cal_minus_beta_brier")
    worse = [n for n, b in res["subsets"].items()
             if b.get("laya_cal_minus_beta_brier") and b["laya_cal_minus_beta_brier"]["ci95"][0] > 0]
    win = bool(all_d and all_d["ci95"][1] < 0 and not worse)
    return {"win": win, "all_pool": all_d, "pools_worse": worse}


def parse(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="r3 export JSONL")
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--expect-n", type=int, default=2167)
    ap.add_argument("--r2-summary", default=None, help="round 2 cv_summary.json (folds must match)")
    ap.add_argument("--shuffle-trajectory", action="store_true")
    ap.add_argument("--no-call", action="store_true", help="ablation: leave the last tool call out")
    ap.add_argument("--decision", default="ear_recovery_success")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--micro-batch", type=int, default=8)
    ap.add_argument("--grad-accum", type=int, default=2)
    ap.add_argument("--encoder-lr", type=float, default=2.5e-5)
    ap.add_argument("--head-lr", type=float, default=1e-4)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--eval-seed", type=int, default=7)
    ap.add_argument("--checks-only", action="store_true", help="run the input checks and stop")
    return ap.parse_args(argv)


def checks(a: argparse.Namespace, recs: List[Dict], folds: List[List[str]]) -> Dict:
    """Input checks before any GPU time; exits on failure."""
    if len(recs) != a.expect_n:
        sys.exit("CHECK FAIL: %d records, expected %d" % (len(recs), a.expect_n))
    versions = {(r.get("template_version"), r.get("export_version")) for r in recs}
    if versions != {("r3", "r3.2.0")}:
        sys.exit("CHECK FAIL: versions %s" % sorted(map(str, versions)))
    if len({r["example_id"] for r in recs}) != len(recs):
        sys.exit("CHECK FAIL: duplicate example_id")
    if a.r2_summary:
        r2 = json.load(open(a.r2_summary))["folds"]
        if [sorted(f) for f in r2] != [sorted(f) for f in folds]:
            sys.exit("CHECK FAIL: folds differ from round 2")
    bad = {}
    for r in recs:
        for b in forbidden(r, render(r, 0.5, a.decision, not a.no_call)):
            bad[b] = bad.get(b, 0) + 1
    if bad:
        sys.exit("CHECK FAIL: forbidden content %s" % bad)
    return {"n": len(recs), "folds_match_r2": bool(a.r2_summary), "forbidden": 0,
            "no_tool_reply": sum(1 for r in recs if not r.get("tool_replies"))}


def main(argv: Optional[List[str]] = None) -> int:
    a = parse(argv)
    os.makedirs(a.out, exist_ok=True)
    recs = [json.loads(l) for l in open(a.data) if l.strip()]
    recs = [r for r in recs if r["decision"] == a.decision]
    folds = cv.task_folds([cv.norm_task(r["task"]) for r in recs], a.folds, a.seed)
    log = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "data_sha": lt.sha(a.data),
           "setting": SETTING, "shuffle_trajectory": a.shuffle_trajectory,
           "with_call": not a.no_call, "amendment": AMENDMENT,
           "budgets": {"user": USER_CHARS, "tool_last": TOOL_LAST, "tool_older": TOOL_OLDER,
                       "error": ERR_CHARS, "call": CALL_CHARS, "k_tool": 3},
           "folds": folds, "checks": checks(a, recs, folds), "counts": cv.counts_table(recs)}
    print(json.dumps({k: log[k] for k in ("checks", "shuffle_trajectory", "with_call", "budgets")}, indent=1),
          flush=True)
    print("sample text:\n" + render(recs[0], 0.5, a.decision, not a.no_call), flush=True)
    if a.checks_only:
        print("checks passed")
        return 0

    sa = cv.setting_args(a, SETTING)
    for i, fold in enumerate(folds):
        held = set(fold)
        outer_beta(recs, held)
        tr = [r for r in recs if cv.norm_task(r["task"]) not in held]
        ho = [r for r in recs if cv.norm_task(r["task"]) in held]
        if a.shuffle_trajectory:
            tr, ho = shuffle_traj(tr, 1000 + i), shuffle_traj(ho, 2000 + i)
        ib = inner_beta(tr)
        tr_t = [dict(r, text=render(r, ib[r["example_id"]], a.decision, not a.no_call)) for r in tr]
        ho_t = [dict(r, text=render(r, r["beta_oof"], a.decision, not a.no_call)) for r in ho]
        t0 = time.time()
        p = cv.fit_and_predict(tr_t, ho_t, os.path.join(a.out, "cv", "f%d" % i), sa, False)
        by_id = {r["example_id"]: r for r in recs}
        for r, pi in zip(ho_t, p):
            by_id[r["example_id"]]["laya_raw"] = pi
        print("fold %d/%d: %d train, %d held, %.0f s" % (i + 1, len(folds), len(tr), len(ho), time.time() - t0),
              flush=True)

    log["stack_weights"] = cross_fit_stack(recs, folds)
    for r in recs:
        r["split"], r["beta"] = "test", r["beta_oof"]
    with open(os.path.join(a.out, "predictions.jsonl"), "w") as fh:
        for r in recs:
            fh.write(json.dumps({k: r.get(k) for k in cv.KEEP + ("beta_recal",)}) + "\n")
    res = ev.evaluate(recs, a.eval_seed, oof=True)
    v = verdict(res)
    # Same rule against the recalibrated Beta (same stack, no Laya input).
    rec2 = [dict(r, beta=r["beta_recal"]) for r in recs]
    v2 = verdict(ev.evaluate(rec2, a.eval_seed, oof=True))
    win = v["win"] and v2["win"]
    res["verdict"] = log["verdict"] = {"win": win, "vs_beta": v, "vs_beta_recalibrated": v2}
    run = os.path.basename(a.out.rstrip("/"))
    head = ["# Round 3 verdict: %s%s%s" % ("WIN" if win else "NO WIN",
                                           " (SHUFFLED CONTROL)" if a.shuffle_trajectory else "",
                                           " (WITHOUT LAST CALL)" if a.no_call else ""), "",
            AMENDMENT, "",
            "Rule: Brier Laya minus Beta CI below 0 on all, no pool CI above 0;",
            "must hold against Beta and against Beta recalibrated by the same stack.",
            "vs Beta: all %s, pools worse %s." % (json.dumps(v["all_pool"]), v["pools_worse"] or "none"),
            "vs recalibrated Beta: all %s, pools worse %s." % (json.dumps(v2["all_pool"]),
                                                             v2["pools_worse"] or "none"),
            "Stack weights per fold: %s" % json.dumps(log["stack_weights"]), ""]
    md = "\n".join(head) + "\n" + ev.markdown(res, {"run": run})
    json.dump(res, open(os.path.join(a.out, "metrics.json"), "w"), indent=2)
    open(os.path.join(a.out, "report.md"), "w").write(md + "\n")
    log["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    json.dump(log, open(os.path.join(a.out, "cv_summary.json"), "w"), indent=2)
    print(md)
    print("done (r3): %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
