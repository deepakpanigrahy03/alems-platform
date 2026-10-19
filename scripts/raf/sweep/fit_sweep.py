#!/usr/bin/env python3
"""
fit_sweep.py: preregistered fit for the A100 sweep (R7, coordinator Oct 19).

  e(c) = a + b c + d c^2     c = prompt tokens / 1000, e = net joules per call
  fitted by least squares on the 10 repeats of each context, separately for
  uncached and cached calls.
  95 percent intervals: bootstrap over repeats, stratified by context (each
  draw resamples the repeats within every context with replacement), 2000
  draws, seed 0, percentile interval.
  Rule (fixed before the data): "faster than linear" only if the d interval
  excludes 0.
  Per 1k slopes: straight line fit on contexts <= 16k and on contexts >= 16k
  (16k is in both), same bootstrap.
Standard library only. Reads sweep.jsonl, writes fit.json and fit.md.
"""

import argparse
import hashlib
import json
import random
import sys
from collections import defaultdict

BOOT, SEED = 2000, 0


def solve(a, b):
    n = len(b)
    m = [row[:] + [bi] for row, bi in zip(a, b)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [m[i][n] / m[i][i] for i in range(n)]


def lsq(xs, ys, deg):
    k = deg + 1
    ata = [[sum(x ** (i + j) for x in xs) for j in range(k)] for i in range(k)]
    aty = [sum(y * x ** i for x, y in zip(xs, ys)) for i in range(k)]
    return solve(ata, aty)


def pct(v, q):
    v = sorted(v)
    return v[int(q * (len(v) - 1))]


def fit_with_ci(by_ctx, ctxs, deg, rng):
    xs = [c for c in ctxs for _ in by_ctx[c]]
    ys = [y for c in ctxs for y in by_ctx[c]]
    point = lsq(xs, ys, deg)
    draws = []
    for _ in range(BOOT):
        bx, by = [], []
        for c in ctxs:
            ys_c = by_ctx[c]
            for _ in ys_c:
                bx.append(c)
                by.append(rng.choice(ys_c))
        draws.append(lsq(bx, by, deg))
    return [{"point": point[i], "lo": pct([d[i] for d in draws], 0.025),
             "hi": pct([d[i] for d in draws], 0.975)} for i in range(deg + 1)]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True, help="output prefix")
    a = ap.parse_args(argv)
    rows = [json.loads(l) for l in open(a.data) if l.strip()]
    sha = hashlib.sha256(open(a.data, "rb").read()).hexdigest()
    res = {"data": a.data, "data_sha256": sha, "n": len(rows), "boot": BOOT, "seed": SEED,
           "c_unit": "prompt tokens / 1000", "e_unit": "net joules per call (GPU board, idle subtracted)",
           "label": "A100, GPU energy only"}
    md = ["# A100 sweep fit (A100, GPU energy only)", "",
          "e(c) = a + b c + d c^2, c in thousands of prompt tokens, e in net J per call; "
          "bootstrap over repeats within each context, %d draws, seed %d." % (BOOT, SEED), ""]
    for cache in ("uncached", "cached"):
        by = defaultdict(list)
        for r in rows:
            if r["cache"] == cache:
                by[r["prompt_tokens"] / 1000.0].append(r["joules_net"])
        ctxs = sorted(by)
        rng = random.Random(SEED)
        q = fit_with_ci(by, ctxs, 2, rng)
        lo_c = [c for c in ctxs if c <= 16.384 + 1e-9]
        hi_c = [c for c in ctxs if c >= 16.384 - 1e-9]
        s_lo = fit_with_ci(by, lo_c, 1, random.Random(SEED + 1))[1]
        s_hi = fit_with_ci(by, hi_c, 1, random.Random(SEED + 2))[1]
        faster = q[2]["lo"] > 0
        res[cache] = {"a": q[0], "b": q[1], "d": q[2], "faster_than_linear": faster,
                      "slope_per_1k_to16k": s_lo, "slope_per_1k_from16k": s_hi}
        f = lambda x: "%.4g [%.4g, %.4g]" % (x["point"], x["lo"], x["hi"])
        md += ["## %s" % cache, "",
               "| term | estimate [95% CI] |", "|---|---|",
               "| a (J) | %s |" % f(q[0]), "| b (J per 1k tokens) | %s |" % f(q[1]),
               "| d (J per (1k tokens)^2) | %s |" % f(q[2]),
               "| slope 2k to 16k (J per 1k) | %s |" % f(s_lo),
               "| slope 16k to 32k (J per 1k) | %s |" % f(s_hi), "",
               "d interval excludes 0: %s, so %s." % (
                   "yes" if faster else "no",
                   "faster than linear may be written" if faster else "do not write faster than linear"), ""]
    json.dump(res, open(a.out + ".json", "w"), indent=2)
    open(a.out + ".md", "w").write("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
