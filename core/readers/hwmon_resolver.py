"""
core/readers/hwmon_resolver.py: find hwmon devices and channels by name, never by number.

Linux numbers hwmon devices (hwmon0, hwmon1, ...) in the order drivers register at
boot. The order changes when firmware, BIOS settings (for example enabling the TPM)
or modules change, so a stored path such as /sys/class/hwmon/hwmon7/energy1_input
can point to nothing after a reboot. Devices are stable by their `name` file and
channels by their `*_label` files; this module resolves paths from those, and
checks stored paths (hints) against them.
"""
from __future__ import annotations

import glob
import logging
import os
from typing import Dict, Iterable, Optional

logger = logging.getLogger(__name__)

HWMON_ROOT = "/sys/class/hwmon"
SPBM_NAMES = ("spbm", "spark")  # spark_hwmon driver registers as 'spbm'


def _read(path: str) -> Optional[str]:
    """Small sysfs read; None if missing or unreadable."""
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return None


def is_device(hwmon_dir: Optional[str], names: Iterable[str] = SPBM_NAMES) -> bool:
    """True if hwmon_dir exists and its name file contains one of names."""
    if not hwmon_dir:
        return False
    name = (_read(os.path.join(hwmon_dir, "name")) or "").lower()
    return any(n in name for n in names)


def find_hwmon(names: Iterable[str] = SPBM_NAMES, root: str = HWMON_ROOT) -> Optional[str]:
    """Directory (with trailing slash) of the first hwmon device whose name matches."""
    names = tuple(names)
    for d in sorted(glob.glob(os.path.join(root, "hwmon*") + "/")):
        if is_device(d, names):
            return d
    return None


def label_paths(hwmon_dir: str, kind: str) -> Dict[str, str]:
    """Map channel label to its input file, for kind 'energy', 'power', 'temp' or 'in'."""
    out = {}
    for lab in sorted(glob.glob(os.path.join(hwmon_dir, kind + "*_label"))):
        label = _read(lab)
        inp = lab[: -len("_label")] + "_input"
        if label and os.path.exists(inp):
            out[label] = inp  # label is the stable identity; the index can move
    return out


def remap_paths(paths: Dict[str, str], kind: str, names: Iterable[str] = SPBM_NAMES,
                root: str = HWMON_ROOT) -> Dict[str, str]:
    """
    Check stored channel paths (key = channel label) against the live device.

    A stored path is kept only if it is the live file for that label; otherwise it
    is replaced by the live one and one warning names the move. Keys with no live
    channel are kept as given (the caller reports them as missing). If the device
    is not present at all, paths are returned unchanged.
    """
    live_dir = find_hwmon(names, root)
    if not live_dir:
        return dict(paths)
    live = label_paths(live_dir, kind)
    out, moved = {}, []
    for key, old in paths.items():
        new = live.get(key, old)
        if new != old:
            moved.append("%s: %s -> %s" % (key, old, new))
        out[key] = new
    missing = [k for k in paths if k not in live]
    if missing:
        logger.warning("hwmon %s channels in hw_config.json not on the live device: %s", kind, ", ".join(missing))
    if moved:
        # hw_config.json is written once at install; numbering drift is normal and handled
        logger.info("hwmon paths moved since hw_config.json was written (%d %s channels): %s",
                       len(moved), kind, "; ".join(moved[:4]) + (" ..." if len(moved) > 4 else ""))
    return out
