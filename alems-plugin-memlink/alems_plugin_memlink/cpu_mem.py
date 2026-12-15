"""
alems_plugin_memlink.cpu_mem: CPU memory traffic in bytes, every run, every platform.

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0.0

What it measures: bytes the CPUs read from and write to memory per interval,
whole machine (all processes), during the energy window.

Source, chosen from what the kernel exposes (never from the machine's name):
  1. memory controller PMU (Intel uncore_imc*): CAS read and write counts;
     bytes from the event's own .scale and .unit. MEASURED.
  2. core PMU (ARM PMUv3): last level cache read misses and L2 write-backs,
     times the cache line size. INFERRED: a write-back can be absorbed by a
     lower cache level, and prefetch fills are not all counted.
  3. neither: status 'unavailable' with the reason.

Configuration (never hardcoded; ~/.alemsrc or shell, shell wins):
    ALEMS_CPU_MEM_ENABLED      1 (default) or 0
    ALEMS_CPU_MEM_INTERVAL_MS  sample interval, default 100

Imports only alems_sdk and this package (CH39-2). Never raises from
is_available(); start() raises, which the core collector records as 'failed'.
"""

import glob
import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from alems_sdk.readers import TrafficReaderABC

from alems_plugin_memlink import perf

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_MS = 100
TABLE_FAMILY = "cpu_mem_traffic"
CACHE_SYSFS = "/sys/devices/system/cpu/cpu0/cache/index*"

# Candidate sources in order of preference. Adding a platform = adding a row here
# (PMU name prefix, read event, write event); the reader code does not change.
SOURCES = (
    {"pmu_prefix": "uncore_imc", "read": "cas_count_read", "write": "cas_count_write",
     "method_id": "cpu_mem_traffic_imc_v1", "fidelity": "MEASURED"},
    {"pmu_prefix": "armv8_pmuv3", "read": "ll_cache_miss_rd", "write": "l2d_cache_wb",
     "method_id": "cpu_mem_traffic_pmu_v1", "fidelity": "INFERRED"},
)


def _env_int(name, default):
    # type: (str, int) -> int
    """Integer from the environment; default when unset or invalid (logged)."""
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("cpu_mem reader: bad %s=%r, using %s", name, raw, default)
        return default


def line_size():
    # type: () -> Optional[int]
    """Coherency line size of the largest cache level from sysfs; None when not exposed."""
    best = None  # type: Optional[tuple]
    for d in glob.glob(CACHE_SYSFS):
        try:
            level = int(open(os.path.join(d, "level")).read())
            size = int(open(os.path.join(d, "coherency_line_size")).read())
        except (OSError, ValueError):
            continue
        if best is None or level > best[0]:
            best = (level, size)
    return best[1] if best else None


def find_source():
    # type: () -> Optional[Dict[str, Any]]
    """The first source whose PMU devices and both events exist; None otherwise."""
    devices = perf.pmu_devices()
    for src in SOURCES:
        pmus = [d for d in devices if d.startswith(src["pmu_prefix"])
                and os.path.exists(os.path.join(perf.SYSFS_PMU_ROOT, d, "events", src["read"]))
                and os.path.exists(os.path.join(perf.SYSFS_PMU_ROOT, d, "events", src["write"]))]
        if pmus:
            return dict(src, pmus=pmus)
    return None


class CpuMemTrafficReader(TrafficReaderABC):
    """Whole machine CPU memory read and write bytes for the energy window."""

    ALEMS_PLUGIN_META = {"plugin_id": "memlink_cpu_mem", "family": "measurement",
                         "extension_point": "alems.readers.traffic", "version": "1.0.0",
                         "sdk_range": ">=1.0,<2.0"}
    FIDELITY = "MEASURED"   # per source; the result carries the source's fidelity
    METHOD_ID = "cpu_mem_traffic_imc_v1"   # registry key; each result row carries the method actually used

    def __init__(self, config=None):
        # type: (Optional[Dict[str, Any]]) -> None
        self._cfg = dict(config or {})
        self.interval_ms = _env_int("ALEMS_CPU_MEM_INTERVAL_MS", DEFAULT_INTERVAL_MS)
        self._src = None      # type: Optional[Dict[str, Any]]
        self._reason = None   # type: Optional[str]
        self._fds = []        # type: List[tuple]   # (fd, 'read' or 'write', bytes per count)
        self._samples = []    # type: List[Dict[str, Any]]
        self._missed = 0
        self._stop = threading.Event()
        self._thread = None   # type: Optional[threading.Thread]

    def get_name(self):
        # type: () -> str
        return "cpu_mem"

    def is_available(self):
        # type: () -> bool
        """True when enabled, counters are permitted and a source exists; never raises."""
        try:
            return self._check()
        except Exception as exc:   # a probe error is a reason, never a crash
            self._reason = "probe failed: %s" % exc
            return False

    def _check(self):
        # type: () -> bool
        if _env_int("ALEMS_CPU_MEM_ENABLED", 1) == 0:
            self._reason = "disabled by ALEMS_CPU_MEM_ENABLED=0"
            return False
        level = perf.paranoid_level()
        if level is None:
            self._reason = "no perf events on this platform (no %s)" % perf.PARANOID_PATH
            return False
        if level > 0:   # whole machine counting needs paranoid <= 0 without privileges
            self._reason = "perf_event_paranoid=%d: whole machine counters need <= 0" % level
            return False
        self._src = find_source()
        if self._src is None:
            self._reason = "no memory controller or core PMU with read and write events (checked: %s)" % ", ".join(
                s["pmu_prefix"] for s in SOURCES)
            return False
        return True

    def start(self):
        # type: () -> None
        """Open every counter, then sample on a background thread; raises when none opens."""
        src, lsize = self._src, line_size()
        for pmu in src["pmus"]:
            for kind in ("read", "write"):
                factor = perf.event_byte_factor(pmu, src[kind]) or lsize   # declared unit first, else line size
                for cpu in perf.pmu_cpus(pmu):
                    fd = perf.open_counter(pmu, src[kind], cpu)
                    if fd is not None:
                        self._fds.append((fd, kind, factor))
        if not self._fds:
            raise RuntimeError("no counter could be opened on %s" % ", ".join(src["pmus"]))
        self._line_size = lsize
        self._thread = threading.Thread(target=self._loop, name="alems-cpu-mem", daemon=True)
        self._thread.start()

    def _loop(self):
        # type: () -> None
        """Read every counter each interval and store the deltas as one sample."""
        prev, t_prev = self._read_all(), time.monotonic_ns()
        while not self._stop.wait(self.interval_ms / 1000.0):
            cur, t_now = self._read_all(), time.monotonic_ns()
            self._samples.append(self._sample(prev, cur, t_prev, t_now))
            prev, t_prev = cur, t_now

    def _read_all(self):
        # type: () -> List[Optional[int]]
        return [perf.read_counter(fd) for fd, _, _ in self._fds]

    def _sample(self, prev, cur, t0, t1):
        # type: (List[Optional[int]], List[Optional[int]], int, int) -> Dict[str, Any]
        """One interval: counts and bytes per direction; a missing read makes bytes NULL (MIC-1)."""
        counts = {"read": 0, "write": 0}
        byts = {"read": 0.0, "write": 0.0}   # type: Dict[str, Optional[float]]
        flag = "VALID"
        for (fd, kind, factor), a, b in zip(self._fds, prev, cur):
            if a is None or b is None or b < a:
                self._missed += 1
                byts[kind], flag = None, "PARTIAL"
                continue
            counts[kind] += b - a
            if byts[kind] is not None:
                byts[kind] = None if factor is None else byts[kind] + (b - a) * factor
        return {"t_start_ns": t0, "t_end_ns": t1, "interval_ns": t1 - t0,
                "read_bytes": None if byts["read"] is None else int(byts["read"]),
                "write_bytes": None if byts["write"] is None else int(byts["write"]),
                "counts_json": json.dumps(counts), "measurement_scope": "machine_wide",
                "quality_flag": flag}

    def stop(self):
        # type: () -> Dict[str, Any]
        """Stop sampling, close the counters and return the run result."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        for fd, _, _ in self._fds:
            perf.close_counter(fd)
        samples, self._fds = self._samples, []
        if not samples:
            return self._result("failed", "no_samples: window shorter than one interval or reads failed", [])
        return self._result("measured", None, samples)

    def unavailable_result(self):
        # type: () -> Dict[str, Any]
        return self._result("unavailable", self._reason, [])

    def failed_result(self, reason):
        # type: (str) -> Dict[str, Any]
        return self._result("failed", reason, [])

    def _result(self, status, reason, samples):
        # type: (str, Optional[str], List[Dict[str, Any]]) -> Dict[str, Any]
        """Run record plus samples, in the shape core persistence writes for this family."""
        src = self._src or {}
        return {
            "table_family": TABLE_FAMILY, "reader": self.get_name(),
            "method_id": src.get("method_id"), "fidelity": src.get("fidelity"),   # NULL: no source, no method
            "status": status, "reason": reason, "source": ",".join(src.get("pmus") or []) or None,
            "interval_ms": self.interval_ms, "sample_count": len(samples),
            "config_json": json.dumps({"read_event": src.get("read"), "write_event": src.get("write"),
                                       "line_size": getattr(self, "_line_size", None),
                                       "paranoid": perf.paranoid_level()}),
            "quality_json": json.dumps({"missed_reads": self._missed}),
            "samples": samples,
        }
