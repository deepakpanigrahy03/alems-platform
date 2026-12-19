"""
core/execution/tools/fixtures.py: benchmark mode for the tool layer (SPEC 46.18c2, B16).

Benchmark mode is on when ALEMS_BENCHMARK=1, for every entry path (run_experiment, sequencer, campaign).
In benchmark mode the tools read only frozen inputs:
  database_query and the stub endpoints read the store snapshot (read only);
  file_processor works in a per execution directory holding copies of the frozen input files,
  reset before each independent execution;
  every hash (snapshot, each input file) must match config/benchmark_fixtures.yaml, else activation
  refuses with BenchmarkFixtureError. The fixture_version (one hash over snapshot, files and stub
  contract) is exported as ALEMS_FIXTURE_VERSION and recorded per tool call and per run.
Python 3.9 compatible.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
from typing import Any, Dict, Optional

import yaml

logger = logging.getLogger(__name__)

CONFIG = os.path.join("config", "benchmark_fixtures.yaml")
_STATE = {}  # type: Dict[str, Any]


class BenchmarkFixtureError(RuntimeError):
    """Benchmark mode cannot start: a frozen input is missing or its hash differs."""


def benchmark_mode() -> bool:
    """True when ALEMS_BENCHMARK=1."""
    return os.environ.get("ALEMS_BENCHMARK") == "1"


def sha256_file(path: str) -> str:
    """sha256 of a file, read in 1 MB blocks."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fixture_version(snapshot_sha: str, file_shas: Dict[str, str], stub_contract: str) -> str:
    """One hash over the snapshot, every input file (by name) and the stub contract."""
    h = hashlib.sha256()
    h.update(snapshot_sha.encode())
    for name in sorted(file_shas):
        h.update(("%s=%s" % (name, file_shas[name])).encode())
    h.update(stub_contract.encode())
    return h.hexdigest()


def _load(path: Optional[str] = None) -> Dict[str, Any]:
    p = path or CONFIG
    if not os.path.exists(p):
        raise BenchmarkFixtureError("benchmark fixture config missing: %s (run scripts/benchmark/freeze_fixtures.py)" % p)
    with open(p) as fh:
        return yaml.safe_load(fh) or {}


def activate(config_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Verify every frozen input and export the benchmark environment (once per process).

    Raises:
        BenchmarkFixtureError on a missing file or any hash mismatch.
    """
    if _STATE.get("active"):
        return _STATE
    cfg = _load(config_path)
    snap = os.path.expanduser(cfg["snapshot"]["path"])
    if not os.path.exists(snap):
        raise BenchmarkFixtureError("snapshot missing: %s" % snap)
    got = sha256_file(snap)
    if got != cfg["snapshot"]["sha256"]:
        raise BenchmarkFixtureError("snapshot hash %s differs from frozen %s" % (got, cfg["snapshot"]["sha256"]))
    fdir = cfg["files"]["dir"]
    shas = {}
    for name, want in cfg["files"]["sha256"].items():
        p = os.path.join(fdir, name)
        if not os.path.exists(p) or sha256_file(p) != want:
            raise BenchmarkFixtureError("fixture file %s missing or changed" % p)
        shas[name] = want
    fv = fixture_version(got, shas, cfg["stub_contract"])
    if fv != cfg["fixture_version"]:
        raise BenchmarkFixtureError("fixture_version %s differs from frozen %s" % (fv, cfg["fixture_version"]))
    os.environ["ALEMS_STUB_SNAPSHOT"] = snap
    os.environ["ALEMS_FIXTURE_VERSION"] = fv
    _STATE.update(active=True, cfg=cfg, snapshot=snap, fixture_version=fv, files_dir=fdir,
                  workdir=tempfile.mkdtemp(prefix="alems_bench_"))
    reset_workdir()
    logger.info("benchmark mode: fixture_version %s, snapshot %s", fv, snap)
    return _STATE


def activate_if_benchmark() -> Optional[Dict[str, Any]]:
    """activate() in benchmark mode, else None."""
    return activate() if benchmark_mode() else None


def snapshot_path() -> str:
    """Read only snapshot used by database_query and the stub in benchmark mode."""
    return activate()["snapshot"]


def workdir() -> str:
    """Per process work directory of file_processor in benchmark mode."""
    return activate()["workdir"]


def reset_workdir() -> None:
    """Fresh copies of the frozen input files; files written by an earlier execution are removed."""
    if not _STATE.get("active"):
        return
    wd = _STATE["workdir"]
    shutil.rmtree(wd, ignore_errors=True)
    os.makedirs(wd)
    for name in _STATE["cfg"]["files"]["sha256"]:
        shutil.copy2(os.path.join(_STATE["files_dir"], name), os.path.join(wd, name))


def reset_workdir_if_benchmark() -> None:
    """Reset before an independent execution, in benchmark mode only."""
    if benchmark_mode():
        activate()
        reset_workdir()


def endpoint_delay_s(endpoint: str) -> float:
    """Fixed stub delay for an endpoint in benchmark mode (config stub_delays_s), else 0."""
    if not benchmark_mode():
        return 0.0
    return float((activate()["cfg"].get("stub_delays_s") or {}).get(endpoint, 0.0))
