#!/usr/bin/env python3
"""
sweep_rows.py: LaTeX table rows for the A100 sweep appendix table (R7).

One row per context: context tokens & uncached median net J & uncached IQR &
cached median net J & cached IQR & cached over uncached (medians). All on
net joules (idle subtracted); medians match summary.md, while the IQR here
is of net joules (summary.md's IQR column is of raw joules); quantiles by
statistics.quantiles n=4. Generated from sweep.jsonl, never typed. The file starts with a data
row (no \\multicolumn, no header); the table environment and header live in
the paper. Standard library only.
"""

import argparse
import hashlib
import json
import statistics
import sys
from collections import defaultdict


def iqr(xs):
    q = statistics.quantiles(xs, n=4)
    return q[2] - q[0]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    raw = open(a.data, "rb").read()
    rows = [json.loads(l) for l in raw.decode().splitlines() if l.strip()]
    by = defaultdict(list)
    for r in rows:
        by[(r["prompt_tokens"], r["cache"])].append(r["joules_net"])
    lines = []
    for c in sorted({k[0] for k in by}):
        u, k = by[(c, "uncached")], by[(c, "cached")]
        mu, mk = statistics.median(u), statistics.median(k)
        n = lambda x: "{:,.0f}".format(x).replace(",", "{,}")
        lines.append("%s & %s & %s & %s & %s & %.2f \\\\" % (
            n(c), n(mu), n(iqr(u)), n(mk), n(iqr(k)), mk / mu))
    body = "\n".join(lines) + "\n"
    open(a.out, "w").write(body)
    sys.stdout.write(body)
    sys.stderr.write("from %s sha256 %s\n" % (a.data, hashlib.sha256(raw).hexdigest()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
