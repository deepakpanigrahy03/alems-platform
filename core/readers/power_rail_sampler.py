"""
core/readers/power_rail_sampler.py

PowerRailSampler — reads all POWER rails from SPBM hwmon at configurable Hz.
Reads the limit channels once at start: limits from power*_cap and ceilings from power*_max (run_power_caps),
and the live reading on each limit channel from power*_input (run_power_channel_readings). Before 2026-12-30
the _input reading was stored as the limit in run_power_limits.
Decoupled from SPBMSampler and energy_samples_v2 — independent timestamp stream.

PAC-2 compliant: init failure falls back gracefully, never crashes energy_engine.
All paths sourced from hw_config.json power_paths — no hardcoded hwmon numbers.

Rail mapping matches power_rails registry (v57 migration):
    rail_id 1-10: POWER rails sampled at frequency
    limit_id 1-4: LIMIT rails read once at start

Data flow:
    PowerRailSampler.start()
        -> reads power limits once -> stored in self.limits_snapshot
        -> starts background thread at self.hz
    PowerRailSampler.stop()
        -> returns PowerRailResult(samples, limits_snapshot)
    experiment_runner inserts:
        db.insert_power_rail_samples(run_id, result.samples)
        db.insert_run_power_caps(run_id, result.caps_snapshot)
        db.insert_run_power_channel_readings(run_id, result.channel_readings)
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# Rail name -> rail_id mapping (matches v57 seed)
RAIL_IDS: Dict[str, int] = {
    "dc_input":  1,
    "sys_total": 2,
    "soc_pkg":   3,
    "cpu_gpu":   4,
    "cpu_p":     5,
    "cpu_e":     6,
    "vcore":     7,
    "gpu":       8,
    "prereg":    9,
    "dla":       10,
}

# Limit name -> limit_id mapping (matches v59 seed)
LIMIT_IDS: Dict[str, int] = {
    "pl1":    1,
    "pl2":    2,
    "syspl1": 3,
    "syspl2": 4,
}

# All rails to sample (POWER kind only — no limits)
POWER_RAIL_KEYS = list(RAIL_IDS.keys())

# Limit keys read once per run
LIMIT_KEYS = list(LIMIT_IDS.keys())


@dataclass
class PowerRailSample:
    """One instantaneous power reading for one rail at one timestamp."""
    timestamp_ns: int
    interval_ns:  Optional[int]   # None for first sample
    rail_id:      int
    power_mw:     float


@dataclass
class PowerRailResult:
    """Returned by PowerRailSampler.stop()."""
    samples:         List[PowerRailSample] = field(default_factory=list)
    limits_snapshot: Dict[int, float] = field(default_factory=dict)
    # limits_snapshot: kept empty since 2026-12-30 (it held channel readings, not limits)
    caps_snapshot:    Dict[int, tuple] = field(default_factory=dict)
    # caps_snapshot: {limit_id -> (cap_mw, max_mw, source)}; None stays None (never 0)
    channel_readings: Dict[int, tuple] = field(default_factory=dict)
    # channel_readings: {limit_id -> (value_mw, read_at_ns)}: the live power on each limit channel


def _read_uw(path: str) -> Optional[float]:
    """Read µW value from sysfs path, return mW. Returns None on error."""
    try:
        raw = Path(path).read_text().strip()
        return float(raw) / 1000.0  # µW -> mW
    except Exception as e:
        logger.debug("PowerRailSampler: failed to read %s: %s", path, e)
        return None


class PowerRailSampler:
    """
    Samples all POWER rails from SPBM hwmon at hz frequency.
    Reads power limits once at start.

    Args:
        power_paths: dict from hw_config.json spbm.power_paths
                     e.g. {"dc_input": "/sys/class/hwmon/hwmon7/power7_input", ...}
        hz:          sampling frequency (default 10)
    """

    def __init__(self, power_paths: Dict[str, str], hz: int = 10):
        self.hz = hz
        self._interval_s = 1.0 / hz
        # stored paths carry hwmon numbers that change across reboots: check them
        # against the live spbm device by channel label (hwmon_resolver)
        from core.readers.hwmon_resolver import remap_paths
        power_paths = remap_paths(power_paths or {}, "power")

        # Resolve paths for POWER rails
        self._rail_paths: Dict[int, str] = {}
        for key, rail_id in RAIL_IDS.items():
            if key in power_paths:
                self._rail_paths[rail_id] = power_paths[key]
            else:
                logger.warning("PowerRailSampler: no path for rail '%s' in hw_config", key)

        # Resolve paths for LIMIT rails
        self._limit_paths: Dict[int, str] = {}
        for key, limit_id in LIMIT_IDS.items():
            if key in power_paths:
                self._limit_paths[limit_id] = power_paths[key]
            else:
                logger.warning("PowerRailSampler: no path for limit '%s' in hw_config", key)

        self._samples: List[PowerRailSample] = []
        self._limits_snapshot: Dict[int, float] = {}
        self._caps_snapshot: Dict[int, tuple] = {}      # limit_id -> (cap_mw, max_mw, source)
        self._channel_readings: Dict[int, tuple] = {}   # limit_id -> (value_mw, read_at_ns)
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

    def is_available(self) -> bool:
        """True if at least dc_input rail path exists and is readable."""
        dc_path = self._rail_paths.get(RAIL_IDS["dc_input"])
        if not dc_path:
            return False
        return Path(dc_path).exists()

    def _read_limits_once(self) -> None:
        """
        Read the limit channels once, at start() before sampling begins.

        Each limit channel offers three files: power*_cap (the configured limit), power*_max (the hardware
        ceiling) and power*_input (the live power on that channel, which changes from run to run). The cap and
        ceiling are siblings of the _input path, which hwmon_resolver has already checked by channel label, so no
        hwmon number is typed anywhere.
        """
        self._caps_snapshot.clear()
        self._channel_readings.clear()
        now_ns = time.time_ns()  # when the channel readings were taken; they are readings, not constants
        for limit_id, path in self._limit_paths.items():
            reading = _read_uw(path)
            if reading is not None:
                self._channel_readings[limit_id] = (reading, now_ns)
            self._read_cap_once(limit_id, path)
        logger.debug("PowerRailSampler: caps %s, channel readings %s", self._caps_snapshot, self._channel_readings)

    def _read_cap_once(self, limit_id: int, input_path: str) -> None:
        """
        Read power*_cap and power*_max next to one limit channel's _input file.

        Args:
            limit_id:   power_limits id of the channel.
            input_path: the channel's power*_input path.
        """
        if not input_path.endswith("_input"):
            logger.warning("PowerRailSampler: limit path %s is not an _input file; no cap read", input_path)
            return
        stem = input_path[: -len("_input")]
        cap, ceiling = _read_uw(stem + "_cap"), _read_uw(stem + "_max")
        if cap is None and ceiling is None:
            logger.warning("PowerRailSampler: no _cap or _max next to %s", input_path)
            return
        self._caps_snapshot[limit_id] = (cap, ceiling, "sysfs " + Path(stem).name + "_cap, _max")

    def _sample_loop(self) -> None:
        prev_ts: Optional[int] = None
        while not self._stop_event.is_set():
            tick_start = time.monotonic()
            now_ns = time.time_ns()
            interval_ns = (now_ns - prev_ts) if prev_ts is not None else None
            prev_ts = now_ns

            batch: List[PowerRailSample] = []
            for rail_id, path in self._rail_paths.items():
                val = _read_uw(path)
                if val is not None:
                    batch.append(PowerRailSample(
                        timestamp_ns=now_ns,
                        interval_ns=interval_ns,
                        rail_id=rail_id,
                        power_mw=val,
                    ))

            with self._lock:
                self._samples.extend(batch)

            elapsed = time.monotonic() - tick_start
            sleep_s = self._interval_s - elapsed
            if sleep_s > 0:
                self._stop_event.wait(sleep_s)

    def read_once(self) -> List[Dict]:
        """
        Read every POWER rail once, for a caller with its own schedule and clock.

        Returns one dict per rail: rail_id, power_mw (None when the read failed),
        interval_ns since the previous read_once call, quality_flag, invalid_reason.
        The background loop (start/stop) is unchanged.
        """
        now_ns = time.time_ns()
        prev = getattr(self, "_prev_once_ns", None)
        self._prev_once_ns = now_ns
        rows = []
        for rail_id, path in self._rail_paths.items():
            val = _read_uw(path)
            rows.append({"rail_id": rail_id, "power_mw": val,
                         "interval_ns": (now_ns - prev) if prev is not None else None,
                         "quality_flag": "VALID" if val is not None else "READ_FAILED",
                         "invalid_reason": None if val is not None else "SYSFS_READ_FAILED"})
        return rows

    def start(self) -> None:
        """Read limits once, then start background sampling thread."""
        self._read_limits_once()
        self._stop_event.clear()
        self._samples.clear()
        self._thread = threading.Thread(
            target=self._sample_loop,
            name="PowerRailSampler",
            daemon=True,
        )
        self._thread.start()
        logger.debug("PowerRailSampler: started at %d Hz", self.hz)

    def stop(self) -> PowerRailResult:
        """Stop sampling, return all samples + limits snapshot."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5.0)
        with self._lock:
            result = PowerRailResult(
                samples=list(self._samples),
                limits_snapshot=dict(self._limits_snapshot),
                caps_snapshot=dict(self._caps_snapshot),
                channel_readings=dict(self._channel_readings),
            )
        logger.debug(
            "PowerRailSampler: stopped. %d samples, %d limits",
            len(result.samples), len(result.limits_snapshot),
        )
        return result
