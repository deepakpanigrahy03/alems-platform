"""
alems_plugin_memlink.perf: counting mode hardware counters through perf_event_open.

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0.0

Why this module exists:
    CPU memory traffic is read from the kernel's perf PMU devices
    (/sys/bus/event_source/devices). Python has no perf binding, so the
    syscall is called through ctypes. Everything about an event (PMU type,
    the bit layout of its config fields, its scale and unit) is read from
    sysfs, so no event code or bit position is written in this file.

Never raises from open_counter(): a counter that cannot be opened returns
None with the reason logged, and the caller decides what that means.
"""

import ctypes
import logging
import os
import platform
import struct
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SYSFS_PMU_ROOT = "/sys/bus/event_source/devices"
PARANOID_PATH = "/proc/sys/kernel/perf_event_paranoid"

# The syscall number is the only per architecture fact; the kernel ABI fixes it.
PERF_EVENT_OPEN_NR = {"aarch64": 241, "arm64": 241, "x86_64": 298, "amd64": 298}

# perf_event_attr layout (include/uapi/linux/perf_event.h): the first fields are
# fixed by the ABI; the kernel accepts a zero filled tail up to the size given.
PERF_ATTR_SIZE = 128
ATTR_FLAGS = 0   # count everything; uncore PMUs refuse any exclude_* bit (EINVAL)

# sysfs .unit names and their byte factor; a unit not listed leaves bytes None.
UNIT_BYTES = {"bytes": 1.0, "KiB": 1024.0, "MiB": 1024.0 ** 2, "GiB": 1024.0 ** 3}

_libc = None   # loaded on first use, so importing this module never touches libc


def _syscall():
    # type: () -> Optional[Tuple[object, int]]
    """libc syscall function and this machine's perf_event_open number, or None."""
    global _libc
    nr = PERF_EVENT_OPEN_NR.get(platform.machine().lower())
    if nr is None:
        return None
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
    return _libc.syscall, nr


def paranoid_level():
    # type: () -> Optional[int]
    """kernel.perf_event_paranoid, or None when the file is absent (not Linux)."""
    try:
        with open(PARANOID_PATH) as f:
            return int(f.read().strip())
    except (OSError, ValueError) as exc:
        logger.debug("perf_event_paranoid unreadable: %s", exc)
        return None


def _read(path):
    # type: (str) -> Optional[str]
    """Stripped file text, or None when absent."""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def pmu_devices():
    # type: () -> List[str]
    """Names of every PMU device the kernel exposes (empty off Linux)."""
    try:
        return sorted(os.listdir(SYSFS_PMU_ROOT))
    except OSError:
        return []


def _parse_cpu_list(text):
    # type: (Optional[str]) -> List[int]
    """'0-3,8' -> [0, 1, 2, 3, 8]; empty when text is None."""
    cpus = []  # type: List[int]
    for part in (text or "").split(","):
        if not part:
            continue
        lo, _, hi = part.partition("-")
        cpus.extend(range(int(lo), int(hi or lo) + 1))
    return cpus


def pmu_cpus(pmu):
    # type: (str) -> List[int]
    """CPUs a PMU counts on: 'cpumask' (uncore, one per socket) or 'cpus' (core PMU)."""
    base = os.path.join(SYSFS_PMU_ROOT, pmu)
    return _parse_cpu_list(_read(os.path.join(base, "cpumask")) or _read(os.path.join(base, "cpus")))


def _field_bits(pmu, field):
    # type: (str, str) -> Optional[Tuple[str, int, int]]
    """('config', low, high) for a format field such as 'event' or 'umask'."""
    spec = _read(os.path.join(SYSFS_PMU_ROOT, pmu, "format", field))
    if not spec or ":" not in spec:
        return None
    reg, _, bits = spec.partition(":")
    lo, _, hi = bits.partition("-")
    return reg, int(lo), int(hi or lo)


def event_config(pmu, event):
    # type: (str, str) -> Optional[Dict[str, int]]
    """
    config, config1 and config2 values of a named sysfs event.

    The event file holds 'field=value' pairs; each field's bit range comes
    from the PMU's format directory, so the encoding is never assumed.
    """
    text = _read(os.path.join(SYSFS_PMU_ROOT, pmu, "events", event))
    if not text:
        return None
    regs = {"config": 0, "config1": 0, "config2": 0}
    for pair in text.split(","):
        name, _, val = pair.partition("=")
        bits = _field_bits(pmu, name.strip())
        if bits is None or bits[0] not in regs:
            logger.debug("perf: %s/%s field %s has no known format", pmu, event, name)
            return None
        reg, lo, _ = bits
        regs[reg] |= int(val or "1", 0) << lo   # a bare field name means value 1
    return regs


def event_byte_factor(pmu, event):
    # type: (str, str) -> Optional[float]
    """Bytes per count from the event's .scale and .unit files, or None when not declared."""
    base = os.path.join(SYSFS_PMU_ROOT, pmu, "events", event)
    unit = _read(base + ".unit")
    if unit is None:
        return None
    factor = UNIT_BYTES.get(unit)
    if factor is None:
        return None
    return float(_read(base + ".scale") or "1") * factor


def open_counter(pmu, event, cpu):
    # type: (str, str, int) -> Optional[int]
    """File descriptor of one counting event on one CPU (all processes), or None."""
    call = _syscall()
    ptype = _read(os.path.join(SYSFS_PMU_ROOT, pmu, "type"))
    cfg = event_config(pmu, event)
    if call is None or ptype is None or cfg is None:
        return None
    attr = struct.pack("<IIQQQQQ", int(ptype), PERF_ATTR_SIZE, cfg["config"], 0, 0, 0,
                       ATTR_FLAGS)
    attr += struct.pack("<IIQQ", 0, 0, cfg["config1"], cfg["config2"])   # wakeup, bp_type, config1, config2
    buf = ctypes.create_string_buffer(attr.ljust(PERF_ATTR_SIZE, b"\0"))
    fn, nr = call
    fd = fn(nr, buf, -1, cpu, -1, 0)   # pid -1 with a CPU: every process on that CPU
    if fd < 0:
        logger.debug("perf_event_open %s/%s cpu %d failed: errno %d", pmu, event, cpu, ctypes.get_errno())
        return None
    return fd


def read_counter(fd):
    # type: (int) -> Optional[int]
    """Current 64 bit count of an open counter, or None when the read fails."""
    try:
        data = os.read(fd, 8)
    except OSError as exc:
        logger.debug("perf read fd %d failed: %s", fd, exc)
        return None
    return struct.unpack("<Q", data)[0] if len(data) == 8 else None


def close_counter(fd):
    # type: (int) -> None
    """Close a counter; a close error is logged, never raised."""
    try:
        os.close(fd)
    except OSError as exc:
        logger.debug("perf close fd %d failed: %s", fd, exc)
