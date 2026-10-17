#!/usr/bin/env python3
"""
laya_g4_check.py: G4 acceptance check of laya-serve on GN100.

Measures, through the same client the laya_p decider uses:
1. it answers POST /v1/systemone for decision ear_recovery_success;
2. latency per decision (p50, p95, max) over N requests, sequential, as the
   pre attempt hook calls it;
3. memory of the laya-serve process: resident memory from /proc and, when
   the driver reports it, GPU memory per process (GN100 has unified memory,
   so the resident figure is the one held against the 3 GB budget);
4. the share of requests over the 2 s decider timeout.

Texts are real exported examples (JSONL from laya_export.py) so lengths match
live use; pass --jsonl, else a fixed sample is used.

Usage:
  python laya_g4_check.py --pid $(cat ~/laya/laya-serve.pid) --jsonl laya_e1e1b_v2.jsonl --n 200
"""

import argparse
import json
import statistics
import subprocess
import sys
import time

from alems_plugin_laya import LayaClient, LayaUnavailable

BUDGET_MB = 3 * 1024
TIMEOUT_S = 2.0
SAMPLE = ("decision: ear_recovery_success\n"
          "class: tool_error | option: SR,warm | attempt: 2\n"
          "error: startEngine: Must press the brake fully before starting the engine.\n"
          "last_user: Start the engine.\nlast_agent: call startEngine({})")


def rss_mb(pid: int) -> float:
    """Resident memory of a process tree root, from /proc (MB)."""
    with open("/proc/%d/status" % pid) as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    return float("nan")


def gpu_mb(pid: int):
    """GPU memory reported for the process, or None when the driver gives none."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                              "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if parts and parts[0] == str(pid) and parts[1].isdigit():
            return float(parts[1])
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, required=True, help="laya-serve process id")
    ap.add_argument("--jsonl", default=None)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--template", default="v3", help="template of the served checkpoint (v2 only for the round 1 G4 measurement)")
    ap.add_argument("--p95-max-ms", type=float, default=100.0, help="coordinator pass rule")
    a = ap.parse_args()

    texts = [json.loads(l)["text"] for l in open(a.jsonl)][:a.n] if a.jsonl else [SAMPLE] * a.n
    client = LayaClient(a.url, timeout_s=30.0, template_version=a.template)
    if not client.healthy():
        print("laya-serve not healthy at %s" % a.url)
        return 1
    client.p_yes("ear_recovery_success", texts[0])  # warm up
    lat, ps, errors = [], [], 0
    for t in texts:
        try:
            ps.append(client.p_yes("ear_recovery_success", t))
            lat.append(client.last_latency_ms)
        except LayaUnavailable:
            errors += 1
    lat.sort()
    rss, gpu = rss_mb(a.pid), gpu_mb(a.pid)
    report = {
        "n": len(texts), "errors": errors,
        "latency_ms_p50": round(statistics.median(lat), 1),
        "latency_ms_p95": round(lat[int(0.95 * (len(lat) - 1))], 1),
        "latency_ms_max": round(lat[-1], 1),
        "over_2s": sum(1 for x in lat if x > TIMEOUT_S * 1000),
        "rss_mb": round(rss, 1), "gpu_mb": gpu,
        "budget_mb": BUDGET_MB,
        "within_budget": rss <= BUDGET_MB and (gpu is None or gpu <= BUDGET_MB),
        "p_yes_mean": round(statistics.mean(ps), 3) if ps else None,
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    print(json.dumps(report, indent=2))
    report["p95_max_ms"] = a.p95_max_ms
    report["template"] = a.template
    ok = (errors == 0 and report["within_budget"] and report["over_2s"] == 0
          and report["latency_ms_p95"] <= a.p95_max_ms)
    print("G4 %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
