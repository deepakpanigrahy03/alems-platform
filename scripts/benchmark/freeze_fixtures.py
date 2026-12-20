#!/usr/bin/env python3
"""
scripts/benchmark/freeze_fixtures.py: write config/benchmark_fixtures.yaml (SPEC 46.18c2).

Hashes the snapshot and every frozen input file and computes the one fixture_version that covers the
snapshot, the input files and the stub contract (metrics_null_v1: /metrics and /energy_summary report
null for unknown values). Run once after the snapshot is built; the file is committed.
Usage: freeze_fixtures.py <snapshot path> [files dir]
"""
import os
import sys

sys.path.insert(0, os.getcwd())
from core.execution.tools.fixtures import fixture_version, sha256_file  # noqa: E402

STUB_CONTRACT = "metrics_null_v1+snapshot_label_v1"   # 46.18c3d: snapshot replies labelled with their hash
DELAYS = {"/search": 0.05, "/metrics": 0.05, "/energy_summary": 0.05}   # fixed loopback service time, seconds

snap = sys.argv[1]
fdir = sys.argv[2] if len(sys.argv) > 2 else "config/fixtures/test_files"
files = {n: sha256_file(os.path.join(fdir, n)) for n in sorted(os.listdir(fdir)) if not n.startswith(".")}
ssha = sha256_file(snap)
fv = fixture_version(ssha, files, STUB_CONTRACT)
lines = ["# config/benchmark_fixtures.yaml: frozen inputs of benchmark mode (ALEMS_BENCHMARK=1). Written by",
         "# scripts/benchmark/freeze_fixtures.py; any change to snapshot, files or stub contract needs a new freeze.",
         "fixture_version: %s" % fv, "stub_contract: %s" % STUB_CONTRACT,
         "snapshot:", "  path: %s" % snap, "  sha256: %s" % ssha,
         "files:", "  dir: %s" % fdir, "  sha256:"] + ["    %s: %s" % (n, h) for n, h in files.items()] + \
        ["stub_delays_s:"] + ['  "%s": %s' % (k, v) for k, v in DELAYS.items()]
open("config/benchmark_fixtures.yaml", "w").write("\n".join(lines) + "\n")
print("fixture_version", fv)
