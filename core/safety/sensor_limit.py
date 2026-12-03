"""
core/safety/sensor_limit.py: headroom source from every temperature sensor against a configured limit.

Some machines report no usable limit of their own (no ACPI critical trip, and the
NVIDIA margin covers only the GPU), while another part (for example a CPU
cluster) runs hotter. This source reads every ACPI thermal zone and every
temperature channel of the named hwmon devices, converts each to Celsius, and
reports one reading per sensor:

    headroom_c = limit_c - temperature_c

so the guard's minimum over all sources is decided by the hottest sensor. The
guard derives its levels from the same block (see effective_start_headroom and
effective_stop_headroom): admission needs every sensor at or below start_max_c;
a sensor at or above stop_c is recorded. resume_max_c and resume_hold_s are read
by the external watchdog only, so the start, stop and resume values live in
one place (safety.thermal.sensor_limit in config/app_settings.yaml).

The block is optional. Without it, or when require_hwmon is true and none of the
named hwmon devices exists on this machine, the source is not used and the guard
behaves as before.

Units: hwmon_unit "millicelsius" (the Linux convention, value / 1000) or
"decikelvin" (firmware that reports tenths of a kelvin as if they were
Celsius: value / 100 - 273.2). A converted value outside [valid_min_c,
valid_max_c] is invalid (never decides, never becomes required): a channel in
another unit stays visible in the stored readings without blocking work.
"""

import glob
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

UNITS = ("millicelsius", "decikelvin")
_NUM, _BOOL, _LIST, _TEXT = "number", "bool", "list", "text"
KEYS = {
    "limit_c": _NUM,
    "start_max_c": _NUM,
    "stop_c": _NUM,
    "resume_max_c": _NUM,
    "resume_hold_s": _NUM,
    "zone_types": _LIST,
    "hwmon_names": _LIST,
    "hwmon_unit": _TEXT,
    "require_hwmon": _BOOL,
    "valid_min_c": _NUM,
    "valid_max_c": _NUM,
}


class SensorLimitConfigError(ValueError):
    """The safety.thermal.sensor_limit block is missing a key or has a wrong value."""


def load_sensor_limit(block):
    # type: (Any) -> Dict[str, Any]
    """Validate the block; every key required, no defaults (a safety limit never comes from code)."""
    if not isinstance(block, dict):
        raise SensorLimitConfigError("safety.thermal.sensor_limit must be a mapping")
    errors, out = [], {}  # type: List[str], Dict[str, Any]
    for key, kind in KEYS.items():
        if key not in block:
            errors.append("missing key safety.thermal.sensor_limit.%s" % key)
            continue
        v = block[key]
        if kind == _NUM:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                errors.append("sensor_limit.%s must be a number" % key)
                continue
            v = float(v)
        elif kind == _BOOL and not isinstance(v, bool):
            errors.append("sensor_limit.%s must be true or false" % key)
            continue
        elif kind == _LIST:
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                errors.append("sensor_limit.%s must be a list of names" % key)
                continue
            v = [x.lower() for x in v]
        elif kind == _TEXT:
            v = str(v)
        out[key] = v
    if not errors:
        if out["hwmon_unit"] not in UNITS:
            errors.append("sensor_limit.hwmon_unit must be one of %s" % ", ".join(UNITS))
        if not out["start_max_c"] < out["stop_c"] <= out["limit_c"]:
            errors.append("sensor_limit needs start_max_c < stop_c <= limit_c")
        if not out["resume_max_c"] < out["stop_c"]:
            errors.append("sensor_limit.resume_max_c must be below stop_c")
        if not out["valid_min_c"] < out["valid_max_c"]:
            errors.append("sensor_limit.valid_min_c must be below valid_max_c")
    if errors:
        raise SensorLimitConfigError("; ".join(errors))
    return out


def effective_start_headroom(floor_headroom_c, sl):
    # type: (float, Optional[Dict[str, Any]]) -> float
    """Start headroom: the stricter of the configured floor and limit_c - start_max_c."""
    if not sl:
        return floor_headroom_c
    return max(floor_headroom_c, sl["limit_c"] - sl["start_max_c"])


def effective_stop_headroom(stop_headroom_c, sl):
    # type: (float, Optional[Dict[str, Any]]) -> float
    """Stop (record) headroom: the stricter of the configured stop level and limit_c - stop_c."""
    if not sl:
        return stop_headroom_c
    return max(stop_headroom_c, sl["limit_c"] - sl["stop_c"])


def _read(path):
    # type: (str) -> Optional[str]
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return None


def _int(text):
    # type: (Optional[str]) -> Optional[int]
    if text is None or not text.lstrip("-").isdigit():
        return None
    return int(text)


def _convert(raw, unit):
    # type: (int, str) -> float
    if unit == "decikelvin":
        return round(raw / 100.0 - 273.2, 2)
    return raw / 1000.0


class SensorLimitSource(object):
    """One reading per ACPI zone and per named hwmon channel; headroom against limit_c."""

    name = "sensor_limit"

    def __init__(self, sl, thermal_root="/sys/class/thermal", hwmon_root="/sys/class/hwmon", nvml=None):
        # type: (Dict[str, Any], str, str, Any) -> None
        """sl is a validated block; roots are injectable for tests; nvml is an optional pynvml module."""
        self.cfg = sl
        self._thermal_root, self._hwmon_root = thermal_root, hwmon_root
        self._nvml, self._handle = nvml, None
        self._extras = {}  # type: Dict[str, Any]

    @staticmethod
    def build(sl, **kw):
        # type: (Dict[str, Any], Any) -> Optional[SensorLimitSource]
        """The source, or None when require_hwmon is set and no named hwmon device exists here."""
        src = SensorLimitSource(sl, **kw)
        if sl["require_hwmon"] and not src._hwmon_dirs():
            logger.info("safety guard: sensor_limit not used (no hwmon device named %s)", sl["hwmon_names"])
            return None
        if src._nvml is None:
            try:
                import pynvml  # optional: GPU temperature and power for the sample row
                pynvml.nvmlInit()
                src._nvml = pynvml
            except Exception:
                src._nvml = None
        return src

    def _hwmon_dirs(self):
        # type: () -> List[Tuple[str, str]]
        out = []
        for d in sorted(glob.glob(os.path.join(self._hwmon_root, "hwmon*"))):
            name = (_read(os.path.join(d, "name")) or "").lower()
            if any(n in name for n in self.cfg["hwmon_names"]):
                out.append((d, name))
        return out

    def _sensors(self):
        # type: () -> List[Tuple[str, Optional[float], Dict[str, Any]]]
        """(component, temperature C or None, raw evidence) for every sensor."""
        out = []
        for d in sorted(glob.glob(os.path.join(self._thermal_root, "thermal_zone*"))):
            ztype = (_read(os.path.join(d, "type")) or "").lower()
            if ztype not in self.cfg["zone_types"]:
                continue
            raw = _int(_read(os.path.join(d, "temp")))
            idx = d.rsplit("thermal_zone", 1)[-1]
            out.append(("zone:%s:%s" % (idx, ztype), None if raw is None else raw / 1000.0,
                        {"raw": raw, "unit": "millicelsius"}))
        unit = self.cfg["hwmon_unit"]
        for d, name in self._hwmon_dirs():
            for f in sorted(glob.glob(os.path.join(d, "temp*_input"))):
                ch = os.path.basename(f)[:-len("_input")]
                label = (_read(f[:-len("_input")] + "_label") or ch).strip().lower().replace(" ", "_")
                raw = _int(_read(f))
                out.append(("hwmon:%s:%s" % (name, label), None if raw is None else _convert(raw, unit),
                            {"raw": raw, "unit": unit, "channel": ch}))
        return out

    def read(self, now_mono_ns):
        # type: (int) -> List[Dict[str, Any]]
        """One reading per sensor; unreadable is failed, out of the valid range is invalid, never 0."""
        from core.safety.thermal_guard import reading
        lim, lo, hi = self.cfg["limit_c"], self.cfg["valid_min_c"], self.cfg["valid_max_c"]
        out = []
        for comp, temp, raw in self._sensors():
            raw = dict(raw, temp_c=temp, limit_c=lim)
            if temp is None:
                out.append(reading(self.name, comp, "configured_limit", None, "failed", now_mono_ns, raw))
            elif not lo <= temp <= hi:
                out.append(reading(self.name, comp, "configured_limit", None, "invalid", now_mono_ns, raw))
            else:
                out.append(reading(self.name, comp, "configured_limit", lim - temp, "fresh", now_mono_ns, raw))
        self._extras = self._gpu()
        return out

    def _gpu(self):
        # type: () -> Dict[str, Any]
        """GPU temperature and power from NVML when available; NULL otherwise, never 0."""
        n = self._nvml
        if not n:
            return {}
        out = {}
        try:
            if self._handle is None:
                self._handle = n.nvmlDeviceGetHandleByIndex(0)
            out["gpu_temp_c"] = float(n.nvmlDeviceGetTemperature(self._handle, n.NVML_TEMPERATURE_GPU))
        except Exception:
            pass
        try:
            out["gpu_power_mw"] = float(n.nvmlDeviceGetPowerUsage(self._handle))
        except Exception:
            pass
        try:
            out["gpu_power_limit_mw"] = float(n.nvmlDeviceGetEnforcedPowerLimit(self._handle))
        except Exception:
            pass
        return out

    def sample_extras(self):
        # type: () -> Dict[str, Any]
        """Values for the sample row's gpu_temp_c, gpu_power_mw and gpu_power_limit_mw columns."""
        return dict(self._extras)
