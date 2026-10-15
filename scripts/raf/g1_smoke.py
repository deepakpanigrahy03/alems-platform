#!/usr/bin/env python3
"""
g1_smoke.py: G1 check of a Laya base checkpoint on an HPRC RTX node.

Loads the checkpoint offline, runs template v1 texts one at a time and
batched, and logs latency (p50, p95), peak GPU memory, and output shape.
It does not interpret the decision head; the mapping from outputs to a
probability is confirmed from the Laya repo before G2.

Run on a compute node with HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1.
"""

import argparse
import json
import statistics
import time
from typing import List

import torch
from transformers import AutoModel, AutoTokenizer

SAMPLE = (
    "decision: ear_recovery_success\n"
    "class: tool_error | point: early | option: SR,warm | attempt: 2\n"
    "error: startEngine: Must press the brake fully before starting the engine.\n"
    "last_user: Start the engine for the trip.\n"
    "last_agent: call startEngine({}) || call pressBrakePedal({\"pedalPosition\": 1.0})"
)


def timed(model, tok, texts: List[str], device: str) -> float:
    """Wall time in ms of one forward pass over texts."""
    enc = tok(texts, return_tensors="pt", padding=True, truncation=True,
              max_length=1024).to(device)
    if device == "cuda":
        torch.cuda.synchronize()
    t0 = time.perf_counter()
    with torch.no_grad():
        model(**enc)
    if device == "cuda":
        torch.cuda.synchronize()  # count GPU work, not just the launch
    return (time.perf_counter() - t0) * 1000.0


def pct(xs: List[float], q: float) -> float:
    """q quantile of xs by nearest rank."""
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def main() -> int:
    """Load, warm up, measure, print a JSON report."""
    p = argparse.ArgumentParser()
    p.add_argument("--ckpt", required=True)
    p.add_argument("--n", type=int, default=50)
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--trust-remote-code", action="store_true")
    a = p.parse_args()
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(a.ckpt, trust_remote_code=a.trust_remote_code)
    model = AutoModel.from_pretrained(a.ckpt, trust_remote_code=a.trust_remote_code)
    model.to(device).eval()
    for _ in range(3):  # warm up kernels and caches before timing
        timed(model, tok, [SAMPLE], device)
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    single = [timed(model, tok, [SAMPLE], device) for _ in range(a.n)]
    batched = [timed(model, tok, [SAMPLE] * a.batch, device) for _ in range(10)]
    enc = tok([SAMPLE], return_tensors="pt").to(device)
    with torch.no_grad():
        out = model(**enc)
    shapes = {k: list(v.shape) for k, v in out.items() if hasattr(v, "shape")}
    report = {
        "ckpt": a.ckpt, "device": device,
        "gpu": torch.cuda.get_device_name(0) if device == "cuda" else None,
        "params_m": round(sum(x.numel() for x in model.parameters()) / 1e6, 1),
        "sample_tokens": int(enc["input_ids"].shape[1]),
        "single_ms_p50": round(statistics.median(single), 2),
        "single_ms_p95": round(pct(single, 0.95), 2),
        "batch": a.batch, "batch_ms_p50": round(statistics.median(batched), 2),
        "peak_gpu_mb": round(torch.cuda.max_memory_allocated() / 2**20, 1)
        if device == "cuda" else None,
        "output_shapes": shapes, "model_class": type(model).__name__,
    }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
