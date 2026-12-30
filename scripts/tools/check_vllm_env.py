#!/usr/bin/env python3
"""Check the vLLM venv's package versions against the pinned set (46.31).

Author: Deepak Panigrahy

A chain calls this before its first model, on every machine, so the GN100 and the Spark serve
with the same libraries (Dec 28: a transformers / huggingface_hub / mistral_common mismatch on the
Spark made Mistral fail). --write records the pins once from a known good env.

  check_vllm_env.py [--env /opt/ai-stack/envs/vllm-env] [--pins config/vllm_env_pins.json]
  check_vllm_env.py --write [--force]
Exit 0: all match. 1: a version differs or is missing. 2: the env cannot be read.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PACKAGES = ["vllm", "torch", "transformers", "tokenizers", "huggingface_hub", "mistral_common", "safetensors"]
READ = ("import importlib.metadata as m, json, sys\n"
        "out = {}\n"
        "for p in sys.argv[1:]:\n"
        "    try:\n"
        "        out[p] = m.version(p)\n"
        "    except m.PackageNotFoundError:\n"
        "        out[p] = None\n"
        "print(json.dumps(out))\n")


def versions(env, packages):
    py = os.path.join(env, "bin", "python3")
    if not os.access(py, os.X_OK):
        raise RuntimeError("no python at %s" % py)
    r = subprocess.run([py, "-I", "-c", READ] + list(packages), capture_output=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[-300:])
    return json.loads(r.stdout.decode().strip().splitlines()[-1])


def main(argv=None):
    p = argparse.ArgumentParser(description="vLLM env versions against the pins (46.31).")
    p.add_argument("--env", default=os.environ.get("VLLM_ENV", "/opt/ai-stack/envs/vllm-env"))
    p.add_argument("--pins", default=os.path.join(ROOT, "config", "vllm_env_pins.json"))
    p.add_argument("--write", action="store_true", help="record the env's current versions as the pins")
    p.add_argument("--force", action="store_true", help="with --write: replace an existing pin file")
    a = p.parse_args(argv)
    if a.write:
        if os.path.exists(a.pins) and not a.force:
            print("STOP  pins exist: %s (add --force to replace)" % a.pins)
            return 2
        try:
            got = versions(a.env, PACKAGES)
        except Exception as e:
            print("STOP  cannot read %s: %s" % (a.env, e))
            return 2
        missing = [k for k, v in got.items() if v is None]
        if missing:
            print("STOP  not installed in %s: %s" % (a.env, ", ".join(missing)))
            return 2
        doc = {"recorded_on": socket.gethostname(), "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "env": a.env, "packages": got}
        with open(a.pins, "w") as fh:
            json.dump(doc, fh, indent=2, sort_keys=True)
            fh.write("\n")
        print("pins written: %s" % a.pins)
        for k in sorted(got):
            print("  %-16s %s" % (k, got[k]))
        return 0
    if not os.path.exists(a.pins):
        print("STOP  no pin file %s (record it once with --write on a known good env)" % a.pins)
        return 2
    pins = json.load(open(a.pins))["packages"]
    try:
        got = versions(a.env, sorted(pins))
    except Exception as e:
        print("STOP  cannot read %s: %s" % (a.env, e))
        return 2
    bad = [k for k in sorted(pins) if got.get(k) != pins[k]]
    print("vLLM env %s on %s against %s" % (a.env, socket.gethostname(), os.path.basename(a.pins)))
    for k in sorted(pins):
        print("  %-16s pinned %-12s here %-12s %s" % (k, pins[k], got.get(k), "ok" if k not in bad else "DIFFERS"))
    print("OK" if not bad else "STOP  %d package(s) differ: %s" % (len(bad), ", ".join(bad)))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
