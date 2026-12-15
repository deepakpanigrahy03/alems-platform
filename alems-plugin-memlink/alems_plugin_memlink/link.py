"""
alems_plugin_memlink.link: CPU to GPU link traffic in bytes, every run, every platform.

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0.0

What it measures: bytes sent and received over the link between the CPU and
an NVIDIA GPU per interval, during the energy window.

Source, chosen from what NVML reports (never from the machine's name):
  1. PCIe byte counters (NVML field values PCIE_COUNT_TX/RX_BYTES, cumulative):
     MEASURED, method link_traffic_pcie_nvml_v1.
  2. PCIe throughput (nvmlDeviceGetPcieThroughput, a rate over a short NVML
     window, scaled to the interval): INFERRED, method link_traffic_pcie_rate_v1.
  3. C2C link enabled (Grace class chips such as GB10): no byte counter exists;
     status 'unavailable', the reason points to the inferred C2C payload in the
     GPU memory traffic table (pravaha: all read miss bytes + all write bytes).
  4. no NVML or no NVIDIA GPU (for example Apple silicon, one shared memory):
     status 'unavailable', reason 'not applicable'.

Configuration (never hardcoded; ~/.alemsrc or shell, shell wins):
    ALEMS_LINK_TRAFFIC_ENABLED      1 (default) or 0
    ALEMS_LINK_TRAFFIC_INTERVAL_MS  sample interval, default 100
    ALEMS_GPU_INDEX                 GPU index, default 0

Never raises from is_available(); start() raises, which core records as 'failed'.
"""

import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from alems_sdk.readers import TrafficReaderABC

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_MS = 100
TABLE_FAMILY = "link_traffic"
KIB = 1024.0
C2C_REASON = ("C2C link has no byte counter on this GPU; the inferred C2C payload is in "
              "energy_validation_gpu_mem_traffic_samples (all_read_miss_bytes + all_write_bytes)")


def _env_int(name, default):
    # type: (str, int) -> int
    """Integer from the environment; default when unset or invalid (logged)."""
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("link reader: bad %s=%r, using %s", name, raw, default)
        return default


class LinkTrafficReader(TrafficReaderABC):
    """CPU to GPU link bytes (tx: GPU to host as NVML defines it, rx: host to GPU)."""

    ALEMS_PLUGIN_META = {"plugin_id": "memlink_link", "family": "measurement",
                         "extension_point": "alems.readers.traffic", "version": "1.0.0",
                         "sdk_range": ">=1.0,<2.0"}
    FIDELITY = "MEASURED"   # per source; the result carries the source's fidelity
    METHOD_ID = "link_traffic_pcie_nvml_v1"   # registry key; each result row carries the method actually used

    def __init__(self, config=None):
        # type: (Optional[Dict[str, Any]]) -> None
        self._cfg = dict(config or {})
        self.interval_ms = _env_int("ALEMS_LINK_TRAFFIC_INTERVAL_MS", DEFAULT_INTERVAL_MS)
        self.device = _env_int("ALEMS_GPU_INDEX", 0)
        self._nvml = None     # type: Any
        self._handle = None   # type: Any
        self._mode = None     # type: Optional[str]   # 'counter' or 'rate'
        self._link = None     # type: Optional[str]
        self._reason = None   # type: Optional[str]
        self._samples = []    # type: List[Dict[str, Any]]
        self._stop = threading.Event()
        self._thread = None   # type: Optional[threading.Thread]

    def get_name(self):
        # type: () -> str
        return "cpu_gpu_link"

    def is_available(self):
        # type: () -> bool
        """True when a link byte source exists on this GPU; never raises."""
        try:
            return self._check()
        except Exception as exc:   # an NVML error is a reason, never a crash
            self._reason = "probe failed: %s" % exc
            return False

    def _check(self):
        # type: () -> bool
        if _env_int("ALEMS_LINK_TRAFFIC_ENABLED", 1) == 0:
            self._reason = "disabled by ALEMS_LINK_TRAFFIC_ENABLED=0"
            return False
        try:
            import pynvml
            pynvml.nvmlInit()
        except Exception as exc:
            self._reason = "not applicable: no NVML (%s)" % exc
            return False
        self._nvml = pynvml
        if pynvml.nvmlDeviceGetCount() <= self.device:
            self._reason = "not applicable: no NVIDIA GPU at index %d" % self.device
            return False
        self._handle = pynvml.nvmlDeviceGetHandleByIndex(self.device)
        if self._c2c_enabled():
            self._link, self._reason = "c2c", C2C_REASON
            return False
        self._link = "pcie"
        return self._pick_pcie_mode()

    def _c2c_enabled(self):
        # type: () -> bool
        """True when NVML reports an enabled C2C link; False when it reports none or cannot say."""
        fn = getattr(self._nvml, "nvmlDeviceGetC2cModeInfoV", None)
        if fn is None:
            return False
        try:
            return bool(getattr(fn(self._handle), "isC2cEnabled", 0))
        except Exception as exc:
            logger.debug("link reader: C2C mode query failed: %s", exc)
            return False

    def _pick_pcie_mode(self):
        # type: () -> bool
        """Cumulative byte counters when the driver has them, else the throughput rate."""
        if self._counter_bytes() is not None:
            self._mode = "counter"
            return True
        try:
            self._nvml.nvmlDeviceGetPcieThroughput(self._handle, self._nvml.NVML_PCIE_UTIL_TX_BYTES)
            self._mode = "rate"
            return True
        except Exception as exc:
            self._reason = "PCIe byte counters and throughput not supported: %s" % exc
            return False

    def _counter_bytes(self):
        # type: () -> Optional[tuple]
        """(tx, rx) cumulative PCIe bytes from NVML field values; None when not supported."""
        n = self._nvml
        ids = [getattr(n, "NVML_FI_DEV_PCIE_COUNT_TX_BYTES", None), getattr(n, "NVML_FI_DEV_PCIE_COUNT_RX_BYTES", None)]
        if None in ids:
            return None
        try:
            vals = n.nvmlDeviceGetFieldValues(self._handle, ids)
        except Exception as exc:
            logger.debug("link reader: PCIe counter fields failed: %s", exc)
            return None
        if any(v.nvmlReturn != 0 for v in vals):
            return None
        return vals[0].value.ullVal, vals[1].value.ullVal

    def _rate_bytes(self, seconds):
        # type: (float) -> tuple
        """(tx, rx) bytes for one interval from the KiB/s rate NVML reports."""
        n = self._nvml
        tx = n.nvmlDeviceGetPcieThroughput(self._handle, n.NVML_PCIE_UTIL_TX_BYTES)
        rx = n.nvmlDeviceGetPcieThroughput(self._handle, n.NVML_PCIE_UTIL_RX_BYTES)
        return int(tx * KIB * seconds), int(rx * KIB * seconds)

    def start(self):
        # type: () -> None
        """Begin sampling on a background thread."""
        self._thread = threading.Thread(target=self._loop, name="alems-link-traffic", daemon=True)
        self._thread.start()

    def _loop(self):
        # type: () -> None
        """One sample per interval; a failed read stores NULL bytes, never 0 (MIC-1)."""
        prev, t_prev = (self._counter_bytes() if self._mode == "counter" else None), time.monotonic_ns()
        while not self._stop.wait(self.interval_ms / 1000.0):
            t_now = time.monotonic_ns()
            tx = rx = None  # type: Optional[int]
            try:
                if self._mode == "counter":
                    cur = self._counter_bytes()
                    if cur is not None and prev is not None:
                        tx, rx = cur[0] - prev[0], cur[1] - prev[1]
                    prev = cur
                else:
                    tx, rx = self._rate_bytes((t_now - t_prev) / 1e9)
            except Exception as exc:
                logger.debug("link reader: sample failed: %s", exc)
            self._samples.append({"link": self._link, "t_start_ns": t_prev, "t_end_ns": t_now,
                                  "interval_ns": t_now - t_prev, "tx_bytes": tx, "rx_bytes": rx,
                                  "quality_flag": "VALID" if tx is not None else "MISSING"})
            t_prev = t_now

    def stop(self):
        # type: () -> Dict[str, Any]
        """Stop sampling and return the run result."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        samples = self._samples
        if not samples:
            return self._result("failed", "no_samples: window shorter than one interval", [])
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
        method = {"counter": ("link_traffic_pcie_nvml_v1", "MEASURED"),
                  "rate": ("link_traffic_pcie_rate_v1", "INFERRED")}.get(self._mode, (None, None))
        return {
            "table_family": TABLE_FAMILY, "reader": self.get_name(),
            "method_id": method[0], "fidelity": method[1], "status": status, "reason": reason,
            "source": ("nvml:%s" % self._link) if self._link else None,
            "interval_ms": self.interval_ms, "sample_count": len(samples),
            "config_json": json.dumps({"device": self.device, "mode": self._mode, "link": self._link}),
            "quality_json": json.dumps({"missing": sum(1 for s in samples if s["tx_bytes"] is None)}),
            "samples": samples,
        }
