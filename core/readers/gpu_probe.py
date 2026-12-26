"""
GPU telemetry probe (46.23), vendor neutral.

probe(backend) takes real energy readings from any GPU backend (DCGM, NVML,
MSR PP1, IOKit, ROCm) and says whether energy is really there. Detection,
the doctor and the collector use it, so nothing is "supported" because a
library connected.

Vendor knowledge lives only in DIAGNOSERS, keyed by the backend's SOURCE.
A diagnoser explains why a backend gives no energy and names the fix.
Other vendors add their own entry; the probe itself never changes.
"""
import re
import shutil
import subprocess
import time
from collections import namedtuple
from typing import Callable, Dict, List, Optional, Tuple

ProbeResult = namedtuple("ProbeResult", "source available energy_ok value reason fix")

PROBE_TIMEOUT_S = 5.0
PROBE_POLL_S = 0.5


def _run(cmd, timeout=5):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:
        return None, str(exc)


def _nvidia_diagnose():
    # type: () -> Tuple[str, str]
    """Why NVIDIA telemetry gives no energy, and the fix. ("", "") if nothing found."""
    # 1. GPU state through NVML (the driver itself)
    try:
        import pynvml
        pynvml.nvmlInit()
        try:
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            pynvml.nvmlDeviceGetName(h)
            try:
                pynvml.nvmlDeviceGetMigMode(h)
            except pynvml.NVMLError as exc:
                if "reset" in str(exc).lower():
                    return ("GPU requires reset (NVML: %s)" % exc,
                            "reboot the machine (an integrated GPU cannot be reset alone)")
            except Exception:
                pass
        finally:
            pynvml.nvmlShutdown()
    except Exception as exc:
        text = str(exc)
        if "reset" in text.lower():
            return ("GPU requires reset (NVML: %s)" % text, "reboot the machine")
    # 2. DCGM service
    if shutil.which("nv-hostengine"):
        code, _ = _run(["pgrep", "-x", "nv-hostengine"])
        if code != 0:
            return ("DCGM host engine not running",
                    "sudo systemctl restart nvidia-dcgm; reason in /var/log/nv-hostengine.log")
    # 3. DCGM major version vs the driver's CUDA major version
    if shutil.which("dcgmi") and shutil.which("nvidia-smi"):
        _, dv = _run(["dcgmi", "--version"])
        _, sm = _run(["nvidia-smi"])
        dm = re.search(r"version:\s*(\d+)\.", dv)
        cm = re.search(r"CUDA Version:\s*(\d+)\.", sm)
        if dm and cm and int(dm.group(1)) < 4 and int(cm.group(1)) >= 13:
            return ("DCGM %s.x is too old for CUDA %s" % (dm.group(1), cm.group(1)),
                    "install datacenter-gpu-manager-4-cuda%s, then restart nvidia-dcgm" % cm.group(1))
    return ("", "")


# backend SOURCE -> diagnoser. Add an entry per vendor; the probe stays unchanged.
DIAGNOSERS = {
    "dcgm": _nvidia_diagnose,
    "nvml": _nvidia_diagnose,
}  # type: Dict[str, Callable[[], Tuple[str, str]]]


def _source(backend):
    return str(getattr(backend, "SOURCE", None) or getattr(backend, "source", None)
               or type(backend).__name__).lower()


def probe(backend, timeout_s=PROBE_TIMEOUT_S, poll_s=PROBE_POLL_S, diagnosers=None):
    # type: (object, float, float, Optional[Dict]) -> ProbeResult
    """Poll read_energy_uj until a real value arrives or timeout_s passes. Never raises."""
    src = _source(backend)
    diagnosers = DIAGNOSERS if diagnosers is None else diagnosers
    try:
        available = bool(backend.is_available())
    except Exception:
        available = False
    value = None
    if available:
        t0 = time.monotonic()
        while True:
            try:
                value = backend.read_energy_uj(gpu_index=0)
            except Exception:
                value = None
            if value is not None or time.monotonic() - t0 >= timeout_s:
                break
            time.sleep(poll_s)
    if value is not None:
        return ProbeResult(src, True, True, value, "energy reading %d uJ" % value, "")
    reason, fix = ("", "")
    diag = diagnosers.get(src)
    if diag:
        try:
            reason, fix = diag()
        except Exception as exc:
            reason = "diagnosis failed: %s" % exc
    if not reason:
        reason = ("connected, but no energy reading within %.0f s" % timeout_s) if available \
            else "backend not available"
    return ProbeResult(src, available, False, None, reason, fix)


def probe_machine(timeout_s=PROBE_TIMEOUT_S):
    # type: (float) -> List[ProbeResult]
    """Probe the GPU backends the collector would consider, in its order.

    Stops at the first backend with real energy. Backends whose library is
    absent on this machine (no DCGM on a Mac) are skipped quietly.
    """
    from core.readers import gpu_collector as gc
    results = []
    candidates = []
    if gc._dcgm_installed():
        candidates.append(gc.DCGMBackend)
    candidates += [gc.NVMLBackend, gc.IOKitBackend, gc.ROCmBackend]
    for cls in candidates:
        try:
            b = cls()
        except Exception:
            continue
        r = probe(b, timeout_s=timeout_s)
        if r.available or r.source in DIAGNOSERS and r.reason != "backend not available":
            results.append(r)
        if r.energy_ok:
            break
    return results
