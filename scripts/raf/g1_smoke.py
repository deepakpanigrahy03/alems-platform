#!/usr/bin/env python3
"""
g1_smoke.py (v2): G1 check of a Laya checkpoint on an HPRC GPU node.

Loads the checkpoint from a local path (compute nodes have no internet),
asks one noul question ("will this recovery succeed") about template v1
texts, and reports latency (single and batched), peak GPU memory, and the
probabilities. With --jsonl it also scores real exported examples and
prints the mean probability per label: the base model is expected to be
near chance, which is why fine tuning is mandatory (spec 2.1).

Run (compute node):
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
  python g1_smoke.py --ckpt $SCRATCH/laya/ckpt/typed \
      --jsonl $SCRATCH/laya/data/laya_pilot_v1.jsonl --n 50
"""

import argparse
import json
import statistics
import time
from typing import Any, Dict, List

import laya
import torch

# The decision asked of Laya. The question text is versioned with the
# template; changing it changes the decision and needs a new version.
QUESTION_NAME = "ear_recovery_success"
QUESTIONS = {
    QUESTION_NAME: {
        "type": "noul",
        "instructions": ("Will this recovery attempt complete the user's task "
                         "correctly, given the failure and the chosen option?"),
    }
}

SAMPLE = (
    "decision: ear_recovery_success\n"
    "class: tool_error | point: early | option: SR,warm | attempt: 2\n"
    "error: startEngine: Must press the brake fully before starting the engine.\n"
    "last_user: Start the engine for the trip.\n"
    "last_agent: call startEngine({}) || call pressBrakePedal({\"pedalPosition\": 1.0})"
)


def sync() -> None:
    """Wait for queued GPU work so timings include it."""
    if torch.cuda.is_available():
        torch.cuda.synchronize()


def p_yes(result: Dict[str, Any]) -> float:
    """P(true) of our noul question from one predict result."""
    return float(result["answers"][QUESTION_NAME]["noul"])


def time_single(agent, text: str, n: int) -> List[float]:
    """Latency in ms of n single predict calls."""
    out = []
    for _ in range(n):
        sync()
        t0 = time.perf_counter()
        agent.predict(text, QUESTIONS)
        sync()
        out.append((time.perf_counter() - t0) * 1000.0)
    return out


def time_batch(agent, texts: List[str], reps: int) -> List[float]:
    """Latency in ms of reps predict_batch calls over texts."""
    out = []
    for _ in range(reps):
        sync()
        t0 = time.perf_counter()
        agent.predict_batch(texts, QUESTIONS, batch_size=len(texts))
        sync()
        out.append((time.perf_counter() - t0) * 1000.0)
    return out


def pct(xs: List[float], q: float) -> float:
    """q quantile by nearest rank."""
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def score_jsonl(agent, path: str, limit: int) -> Dict[str, Any]:
    """Score real exported examples; mean P(yes) per label and subset."""
    recs = [json.loads(l) for l in open(path)][:limit]
    res = agent.predict_batch([r["text"] for r in recs], QUESTIONS, batch_size=32)
    groups: Dict[str, List[float]] = {}
    for r, out in zip(recs, res):
        key = "%s_label%d" % ("resume" if r["is_resume"] else "restart", r["label"])
        groups.setdefault(key, []).append(p_yes(out))
    return {k: {"n": len(v), "mean_p_yes": round(statistics.mean(v), 3)}
            for k, v in sorted(groups.items())}


def main() -> int:
    """Load, warm up, time, score, print one JSON report."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True, help="local checkpoint directory")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--jsonl", default=None, help="exported examples (optional)")
    ap.add_argument("--limit", type=int, default=320)
    a = ap.parse_args()

    t0 = time.perf_counter()
    agent = laya.load(a.ckpt)
    load_s = time.perf_counter() - t0
    for _ in range(3):  # warm up kernels before timing
        agent.predict(SAMPLE, QUESTIONS)
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()

    single = time_single(agent, SAMPLE, a.n)
    batched = time_batch(agent, [SAMPLE] * a.batch, 10)
    sample_out = agent.predict(SAMPLE, QUESTIONS)
    report = {
        "ckpt": a.ckpt, "laya_version": laya.__version__,
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "load_s": round(load_s, 1),
        "single_ms_p50": round(statistics.median(single), 1),
        "single_ms_p95": round(pct(single, 0.95), 1),
        "batch": a.batch,
        "batch_ms_p50": round(statistics.median(batched), 1),
        "per_item_ms_batched": round(statistics.median(batched) / a.batch, 1),
        "peak_gpu_mb": round(torch.cuda.max_memory_allocated() / 2**20, 1)
        if torch.cuda.is_available() else None,
        "sample_p_yes": round(p_yes(sample_out), 3),
        "sample_answer": sample_out["answers"][QUESTION_NAME],
    }
    if a.jsonl:
        report["pilot_base_model"] = score_jsonl(agent, a.jsonl, a.limit)
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
