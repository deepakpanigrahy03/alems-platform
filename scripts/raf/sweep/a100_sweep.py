#!/usr/bin/env python3
"""
a100_sweep.py: per call GPU energy sweep on one A100 (R7, coordinator Oct 18).

Design (R2's sweep design as relayed by the coordinator; R2's field names to
be aligned once its spec arrives):
  contexts  2k, 4k, 8k, 16k, 24k, 32k prompt tokens (only those that fit)
  cache     uncached: a fresh random prompt, so no prefix can be reused
            cached:   the same prompt sent once just before (unmeasured), so
                      vLLM prefix caching reuses it; num_cached_tokens is
                      recorded as proof
  output    exactly 64 tokens (greedy, ignore_eos)
  repeats   10 per cell, cell order shuffled with a fixed seed
  energy    NVML nvmlDeviceGetTotalEnergyConsumption (millijoules since driver
            load, GPU board only) read just before and just after each call;
            idle power measured for 60 s at start and end and subtracted

Model: the FP8 checkpoint used on GN100. The A100 has no FP8 tensor cores, so
vLLM runs FP8 weights with 16 bit compute; recorded in provenance. No A-LEMS,
no store: output is JSONL plus a markdown summary.
"""

import argparse
import hashlib
import json
import os
import platform
import random
import socket
import statistics
import sys
import time

import pynvml

CONTEXTS = (2048, 4096, 8192, 16384, 24576, 32768)
OUT_TOKENS = 64
REPEATS = 10
IDLE_S = 60
TOKEN_LO, TOKEN_HI = 1000, 150000   # plain vocabulary ids, no special tokens


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def energy_mj(handle):
    return pynvml.nvmlDeviceGetTotalEnergyConsumption(handle)


def idle_watts(handle, seconds):
    e0, t0 = energy_mj(handle), time.perf_counter()
    time.sleep(seconds)
    e1, t1 = energy_mj(handle), time.perf_counter()
    return (e1 - e0) / 1000.0 / (t1 - t0)


def random_ids(rng, n):
    return [rng.randrange(TOKEN_LO, TOKEN_HI) for _ in range(n)]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-ctx", type=int, default=32768)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--repeats", type=int, default=REPEATS)
    ap.add_argument("--idle-s", type=int, default=IDLE_S)
    ap.add_argument("--gpu-mem-util", type=float, default=0.92)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)

    import torch
    import vllm
    from vllm import LLM, SamplingParams
    from vllm.inputs import TokensPrompt

    pynvml.nvmlInit()
    dev = int((os.environ.get("CUDA_VISIBLE_DEVICES") or "0").split(",")[0])
    handle = pynvml.nvmlDeviceGetHandleByIndex(0 if os.environ.get("CUDA_VISIBLE_DEVICES") else dev)
    name = pynvml.nvmlDeviceGetName(handle)
    name = name.decode() if isinstance(name, bytes) else name
    mem_gb = pynvml.nvmlDeviceGetMemoryInfo(handle).total / 2**30
    driver = pynvml.nvmlSystemGetDriverVersion()
    driver = driver.decode() if isinstance(driver, bytes) else driver

    contexts = [c for c in CONTEXTS if c <= a.max_ctx]
    cfg_path = os.path.join(a.model, "config.json")
    cfg = json.load(open(cfg_path))
    prov = {
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": socket.gethostname(), "slurm_job": os.environ.get("SLURM_JOB_ID"),
        "gpu": name, "gpu_mem_gb": round(mem_gb, 1), "driver": driver,
        "power_limit_w": pynvml.nvmlDeviceGetPowerManagementLimit(handle) / 1000.0,
        "torch": torch.__version__, "torch_cuda": torch.version.cuda,
        "vllm": vllm.__version__, "python": platform.python_version(),
        "model": a.model, "config_sha256": sha256(cfg_path),
        "quantization": cfg.get("quantization_config"),
        "compute_path": "FP8 weights, 16 bit compute (A100 has no FP8 tensor cores)",
        "energy_counter": "NVML nvmlDeviceGetTotalEnergyConsumption (mJ, GPU board only)",
        "measurement": "no A-LEMS, no store; one call at a time; idle power subtracted",
        "contexts": contexts, "max_ctx_requested": a.max_ctx, "out_tokens": OUT_TOKENS,
        "repeats": a.repeats, "seed": a.seed, "prefix_caching": True,
    }
    print(json.dumps(prov, indent=1), flush=True)

    llm = LLM(model=a.model, max_model_len=max(contexts) + OUT_TOKENS + 256,
              enable_prefix_caching=True, gpu_memory_utilization=a.gpu_mem_util,
              tensor_parallel_size=1, seed=a.seed)
    sp = SamplingParams(max_tokens=OUT_TOKENS, min_tokens=OUT_TOKENS, temperature=0.0,
                        ignore_eos=True)
    rng = random.Random(a.seed)

    def run(ids):
        e0, t0 = energy_mj(handle), time.perf_counter()
        out = llm.generate([TokensPrompt(prompt_token_ids=ids)], sp, use_tqdm=False)[0]
        t1, e1 = time.perf_counter(), energy_mj(handle)
        return out, (e1 - e0) / 1000.0, t1 - t0

    # Unmeasured warm up: one call per context size (kernels, allocator).
    for c in contexts:
        run(random_ids(rng, c))

    prov["idle_w_start"] = idle_watts(handle, a.idle_s)
    cells = [(c, cache, r) for c in contexts for cache in ("uncached", "cached")
             for r in range(a.repeats)]
    random.Random(a.seed + 1).shuffle(cells)

    rows = []
    path = os.path.join(a.out, "sweep.jsonl")
    with open(path, "w") as fh:
        for i, (c, cache, r) in enumerate(cells):
            ids = random_ids(rng, c)           # fresh prompt: never seen before
            if cache == "cached":
                run(ids)                       # warms the prefix cache, not measured
            out, joules, secs = run(ids)
            row = {"order": i, "context_tokens": c, "cache": cache, "repeat": r,
                   "prompt_tokens": len(out.prompt_token_ids),
                   "output_tokens": len(out.outputs[0].token_ids),
                   "cached_tokens": getattr(out, "num_cached_tokens", None),
                   "seconds": round(secs, 4), "joules": round(joules, 3),
                   "joules_net": round(joules - prov["idle_w_start"] * secs, 3),
                   "temp_c": pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)}
            rows.append(row)
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            print(json.dumps(row), flush=True)

    prov["idle_w_end"] = idle_watts(handle, a.idle_s)
    prov["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    prov["sweep_sha256"] = sha256(path)
    json.dump(prov, open(os.path.join(a.out, "provenance.json"), "w"), indent=2)

    def med(xs):
        return statistics.median(xs) if xs else float("nan")

    def iqr(xs):
        if len(xs) < 4:
            return float("nan")
        q = statistics.quantiles(xs, n=4)
        return q[2] - q[0]

    lines = ["# A100 per call energy sweep", "",
             "GPU %s (%.0f GB), driver %s, vLLM %s, torch %s (CUDA %s)." % (
                 name, mem_gb, driver, prov["vllm"], prov["torch"], prov["torch_cuda"]),
             "%s. %s." % (prov["compute_path"], prov["energy_counter"]),
             "Idle power %.1f W at start, %.1f W at end; net joules subtract the start value." % (
                 prov["idle_w_start"], prov["idle_w_end"]), "",
             "| context | cache | n | median J | IQR J | median net J | median s | median cached tokens |",
             "|---|---|---|---|---|---|---|---|"]
    base = None
    ratios = []
    for c in contexts:
        per = {}
        for cache in ("uncached", "cached"):
            rs = [x for x in rows if x["context_tokens"] == c and x["cache"] == cache]
            j = [x["joules"] for x in rs]
            ct = [x["cached_tokens"] for x in rs if x["cached_tokens"] is not None]
            per[cache] = med([x["joules_net"] for x in rs])
            lines.append("| %d | %s | %d | %.2f | %.2f | %.2f | %.3f | %s |" % (
                c, cache, len(rs), med(j), iqr(j), per[cache],
                med([x["seconds"] for x in rs]), med(ct) if ct else "n/a"))
        if base is None:
            base = per["uncached"]
        ratios.append((c, per["uncached"] / base if base else float("nan"),
                       per["cached"] / per["uncached"] if per["uncached"] else float("nan")))
    lines += ["", "| context | uncached net J vs 2k | cached vs uncached (net J) |", "|---|---|---|"]
    lines += ["| %d | %.2f | %.2f |" % r for r in ratios]
    md = "\n".join(lines) + "\n"
    open(os.path.join(a.out, "summary.md"), "w").write(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
