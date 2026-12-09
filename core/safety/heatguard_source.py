"""
core/safety/heatguard_source.py: chip headroom from heatguard's platform backends.

heatguard (installed from the platform requirements file) recognises the machine (GB10, x86, Mac) and reads its
chip sensors with the platform profile's stop level. This source turns those readings into the guard's headroom
readings: headroom = profile stop level - chip temperature. Components with their own published limit (for example
macOS thermal pressure, limit "serious") never set a headroom while below their limit; at or above it they report
zero headroom, so no new work is admitted.

Used by core.safety.hook only where A-LEMS's own sources give no fresh reading (setting safety.thermal.heatguard.mode:
"auto", the default), always ("require"), or never ("off"). Without heatguard installed, build() returns None.
"""

import logging
from typing import Any, Dict, List, Optional

from core.safety.thermal_guard import reading

logger = logging.getLogger(__name__)

NAME = "heatguard"


def _value(entry):
    # type: (Any) -> Optional[float]
    """A profile value, given as a number or as {"value": number, ...}."""
    if isinstance(entry, dict):
        entry = entry.get("value")
    return float(entry) if isinstance(entry, (int, float)) and not isinstance(entry, bool) else None


class HeatguardSource(object):
    """One headroom reading per heatguard chip sensor; components only when at or above their own limit."""

    name = NAME

    def __init__(self, hg_source, stop_c, platform, qualities):
        # type: (Any, float, str, Dict[str, str]) -> None
        """hg_source: a heatguard SensorSource; qualities: heatguard quality word -> guard quality word."""
        self._src, self.stop_c, self.platform, self._q = hg_source, float(stop_c), platform, qualities

    def read(self, now_mono_ns):
        # type: (int) -> List[Dict[str, Any]]
        """Chip readings against the stop level; a failed backend read is one failed reading, never a crash."""
        try:
            rows = self._src.read()
        except Exception as exc:
            logger.warning("safety guard: heatguard read failed: %s", exc)
            return [reading(NAME, "heatguard:%s" % self.platform, "profile_stop", None, "failed", now_mono_ns,
                            {"error": str(exc)})]
        out = []
        for r in rows:
            one = self._one(r, now_mono_ns)
            if one is not None:
                out.append(one)
        return out

    def _one(self, r, now):
        # type: (Any, int) -> Optional[Dict[str, Any]]
        """Chip: stop - temperature. Component: zero headroom at or above its limit, otherwise not reported."""
        kind = getattr(r, "kind", "chip")
        quality = self._q.get(getattr(r, "quality", None), "failed")
        temp = getattr(r, "temp_c", None)
        raw = {"temp_c": temp, "platform": self.platform, "kind": kind}
        comp = "heatguard:%s" % getattr(r, "sensor", "?")
        if kind == "chip":
            head = None if temp is None or quality != "fresh" else self.stop_c - float(temp)
            return reading(NAME, comp, "profile_stop", head, quality if head is not None else _bad(quality),
                           now, dict(raw, stop_c=self.stop_c))
        limit = getattr(r, "limit_c", None)
        if kind == "component" and limit is not None and temp is not None and quality == "fresh" \
                and float(temp) >= float(limit):
            return reading(NAME, comp, "component_limit", 0.0, "fresh", now, dict(raw, limit=limit))
        return None


def _bad(quality):
    # type: (str) -> str
    """A chip reading without a value is never fresh."""
    return "failed" if quality == "fresh" else quality


def build(gpu_timeout_s=2.0):
    # type: (float) -> Optional[HeatguardSource]
    """heatguard's source for this machine, or None (heatguard not installed, or the machine not recognised)."""
    try:
        from heatguard import sensors as hs
        from heatguard.profiles import ProfileSensorSource, load_profile, resolve_auto
    except ImportError:
        return None
    try:
        path, facts = resolve_auto(gpu_timeout_s)
        if not path:
            logger.info("safety guard: heatguard does not recognise this machine (%s)", facts)
            return None
        profile = load_profile(path)
        stop_c = _value((profile.get("values") or {}).get("stop_c"))
        if stop_c is None:
            logger.warning("safety guard: heatguard profile %s has no stop level", profile.get("platform"))
            return None
        if profile.get("sensor_backend") == "macos_pressure":
            from heatguard.macos import MacPressureSource
            src = MacPressureSource(profile)
        else:
            src = ProfileSensorSource(profile, "/sys/class/thermal", "/sys/class/hwmon", None)
    except Exception as exc:
        logger.warning("safety guard: heatguard source not built: %s", exc)
        return None
    qualities = {getattr(hs, "FRESH", "fresh"): "fresh", getattr(hs, "FAILED", "failed"): "failed",
                 getattr(hs, "INVALID", "invalid"): "invalid"}
    return HeatguardSource(src, stop_c, str(profile.get("platform")), qualities)


def has_fresh(sources, now_mono_ns):
    # type: (List[Any], int) -> bool
    """True when any existing source gives at least one fresh headroom now."""
    for s in sources:
        try:
            if any(r.get("quality") == "fresh" and r.get("headroom_c") is not None for r in s.read(now_mono_ns)):
                return True
        except Exception:
            continue
    return False


def add_if_needed(cfg, sources, now_mono_ns, builder=build):
    # type: (Dict[str, Any], List[Any], int, Any) -> Optional[str]
    """Append the heatguard source per safety.thermal.heatguard.mode; returns the decision word."""
    mode = str(((cfg or {}).get("heatguard") or {}).get("mode", "auto")).lower()
    if mode == "off":
        return "off"
    if mode == "auto" and has_fresh(sources, now_mono_ns):
        return "not_needed"
    src = builder()
    if src is None:
        if mode == "require":
            raise RuntimeError("safety.thermal.heatguard.mode is 'require' but heatguard is not available here")
        return "unavailable"
    sources.append(src)
    logger.info("safety guard: heatguard source added (%s, stop %.1f C)", src.platform, src.stop_c)
    return "added"
