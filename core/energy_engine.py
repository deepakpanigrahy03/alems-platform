#!/usr/bin/env python3
"""
================================================================================
ENERGY ENGINE – Main Orchestrator for Module 1
================================================================================

This module ties together all hardware readers and provides a clean interface
for measuring energy consumption during AI workloads. It is designed to be used
as a context manager or directly via start/stop methods.

The EnergyEngine handles:
- Initializing all readers (RAPL, perf, turbostat, sensors, MSR)
- Core pinning for consistent measurements (Req 1.15)
- Idle baseline measurement using research‑grade utility (Req 1.45)
- High‑frequency sampling (Req 1.46)
- Coordinated start/stop of all readers
- Assembling a complete RawEnergyMeasurement object
- Validation of measurement quality

IMPORTANT: This engine returns RAW measurements only.
Baseline correction happens in the analysis layer (EnergyAnalyzer).

All paths and settings come from Module 0’s configuration (hw_config.json,
app_settings.yaml). No hardcoding.

Author: Deepak Panigrahy
================================================================================
"""

import json
import logging
import os
import platform
import queue
import statistics
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from core.readers.factory import ReaderFactory
from core.readers.gpu_collector import GPUCollector
# SPEC 35A: populate reader registries before any ReaderFactory call.
from core.readers.bootstrap import register_all_readers as _register_all_readers
_register_all_readers()
# Platform adapter registry (35C) is used by verify_hardware.py and install.sh.
# energy_engine uses get_platform_capabilities() from core.utils.platform directly.
from core.readers.energy_collector import EnergyCollector

# Sampling policy source kind for thermal zones (config/sampling.yaml, sampling_policy_v2)
_THERMAL_SOURCE = "THERMAL_ZONE"
from core.readers.normalized_writer import NormalizedWriter
from core.readers.legacy_writer import LegacyWriter
from core.utils.platform import get_platform_capabilities
from core.readers.nic_collector import NICCollector

import requests


from core.models.baseline_measurement import BaselineMeasurement
# Import the new raw measurement model (Layer 1)
from core.models.raw_energy_measurement import RawEnergyMeasurement
from core.utils.core_pinner import CorePinner
# Import utilities

from core.utils.validators import MeasurementValidator

# ====================================================================


# ============================================================================
# Fix Python path – ensure core modules are importable
# ============================================================================
project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

# Import the new raw measurement model (Layer 1)
from core.models.raw_energy_measurement import RawEnergyMeasurement
# MSRReader and SchedulerMonitor now via factory — PAC-2 compliant
# PerfReader via factory (self.cpu_reader) — direct import removed (PAC-2)
# ============================================================================
# Import all readers and models
# ============================================================================
from core.readers.rapl_reader import RAPLReader
# MSRReader and SchedulerMonitor now via factory — PAC-2 compliant
from core.readers.factory import ReaderFactory as _ReaderFactory
from core.readers.sensor_reader import SensorReader
# TurbostatReader now via ReaderFactory.get_turbostat_reader() — PAC-2 compliant
from core.utils.core_pinner import CorePinner
# Import utilities

# Import baseline utilities (will be used by analysis layer, not here)
from core.utils.idle_baseline import measure_idle_baseline as measure_baseline
from core.utils.validators import MeasurementValidator



logger = logging.getLogger(__name__)
# Run progress shown in normal mode (39.5.2e rule 2.9).
progress = logging.getLogger("alems.progress")


class EnergyEngine:
    """
    Main energy measurement engine orchestrating all readers.

    This is the primary interface for Modules 2 and 3. It provides:
    1. Context manager for easy measurement (`with engine as m:`)
    2. High‑frequency sampling (Req 1.46)
    3. Idle baseline measurement (Req 1.45) – stored separately, NOT applied
    4. Core pinning (Req 1.15)
    5. Measurement validation
    6. Multiple‑run statistics

    All readers are initialized from the configuration passed in.
    """

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize the energy engine with configuration from Module 0.

        Args:
            config: The complete configuration dictionary, usually loaded from
                    `hw_config.json` and merged with `app_settings.yaml`.
                    Expected to contain sections for each reader and settings.

        The constructor instantiates all readers and sets up logging.
        """
        logger.debug("initializing EnergyEngine, config type %s", type(config))
        logger.debug("config keys: %s", list(config.keys()))
        if "rapl" in config:
            logger.debug("rapl paths: %s", config["rapl"].get("paths", {}))
        if "settings" in config:
            logger.debug("settings keys: %s", list(config["settings"].keys()))

        # interrupt initializations
        self.collect_interrupt_samples = True
        self._workload_pid = 0
        self._interrupt_sample_counter = 0
        self.last_interrupt_samples = []

        # Store configuration
        self.config = config
        self.settings = config.get("settings", {})  # app_settings.yaml content
        

        # --------------------------------------------------------------------
        # Initialize all hardware readers
        # --------------------------------------------------------------------
        # ------------------------------------------------------------------
        # Chunk 1: Platform-aware reader initialisation via ReaderFactory.
        # The factory reads platform.json (written by PlatformDetector) and
        # returns the correct concrete reader for this machine:
        #   MEASURED → RAPLReader / IOKitPowerReader
        #   INFERRED → EnergyEstimator (stub; ML model in Chunk 7)
        #   LIMITED  → DummyEnergyReader (zeros + warning)
        # ------------------------------------------------------------------
 
        # Detect platform once and cache for the process lifetime
        self._platform_caps = get_platform_capabilities()
 
        # Energy reader — primary measurement source
        self.energy_reader = ReaderFactory.get_energy_reader(config, self._platform_caps)
 
        # CPU reader — instruction/cycle counters (PerfReader on Linux)
        self.cpu_reader    = ReaderFactory.get_cpu_reader(config, self._platform_caps)
 
        # Thermal reader — temperature sensors (SensorReader on Linux)
        self.thermal_reader = ReaderFactory.get_thermal_reader(config, self._platform_caps)
        # the platform reader is kept: the harness later swaps self.sensor and
        # self.thermal_reader for the zone reader (ThermalReaderV2), which knows only
        # thermal zones (no AMD k10temp, no GB10 board channels)
        self._platform_thermal = self.thermal_reader
        self._platform_ready = False
 
        # ------------------------------------------------------------------
        # Keep existing readers that are not yet factorised (Chunks 2-7)
        # These are still directly instantiated until their chunk arrives.
        # ------------------------------------------------------------------
        self.rapl      = self.energy_reader          # alias: existing code uses self.rapl
        self.perf      = self.cpu_reader             # alias: existing code uses self.perf
        self.sensor    = self.thermal_reader         # alias: existing code uses self.sensor
        self.gpu_collector = GPUCollector(rapl_reader=self.rapl)
        self.last_gpu_samples = []
        # Traffic readers (alems.readers.traffic) run with the energy window;
        # results are buffered here for the harness, never written by the engine (EEI-1).
        from core.readers.traffic_collector import TrafficCollector
        self.traffic_collector = TrafficCollector()
        self.last_traffic = []
        self.last_v2_samples = []          # NormalizedWriter samples, inserted post run_id
        self.last_legacy_samples = []      # LegacyWriter samples, inserted post run_id
        # EnergyCollector replaces SPBMSampler and _sampling_loop (16B3).
        # Platform differences declared in reader.get_measurement_schema().
        # Zero platform-specific branching here — collector is generic.
        self._energy_collector = None      # initialized in start_measurement per run
        # B13: validate the sampling policy and warm the capability probe now, so a
        # bad policy stops before any run and the probe never runs inside a run.
        try:
            from core.readers import sampling_policy
            sampling_policy.validate()
            _rdr = getattr(self, "energy_reader", None)
            if _rdr is not None:
                sampling_policy.probe_hz(_rdr)
        except Exception as e:
            logger.error("sampling policy check at engine start failed: %s", e)
            raise
        self._nic_collector = None         # SPEC_03A: initialized in start_measurement
        self.last_spbm_samples = []        # kept for backward compat, always empty now

        # PowerRailSampler: reads all 10 SPBM power rails at 10 Hz — GN100 only
        try:
            from core.readers.power_rail_sampler import PowerRailSampler
            _power_paths = _get_power_paths() if hasattr(self, '_get_power_paths') else {}
            if not _power_paths:
                import json, pathlib
                _cfg = pathlib.Path(__file__).parent.parent / "config" / "hw_config.json"
                try:
                    _power_paths = json.loads(_cfg.read_text()).get("spbm", {}).get("power_paths", {})
                except Exception:
                    _power_paths = {}
            if _power_paths:
                self.power_rail_sampler = PowerRailSampler(_power_paths, hz=10)
            else:
                self.power_rail_sampler = None
        except Exception as e:
            logger.warning("PowerRailSampler init failed (PAC-2): %s", e)
            self.power_rail_sampler = None
        self.last_rail_result = None

        # PAC-2 compliant: TurbostatReader now via factory (Chunk 7 factorisation)
        # Linux x86 -> TurbostatReader, macOS/other -> DummyTurbostatReader
        self.turbostat = ReaderFactory.get_turbostat_reader(config, self._platform_caps, self.energy_reader)
        # PAC-2 compliant: MSRReader and SchedulerMonitor via factory (Chunk 7)
        # Linux x86 -> MSRReader, macOS/other -> DummyMSRReader
        # Linux     -> SchedulerMonitor, macOS/other -> DummySchedulerMonitor
        self.msr       = _ReaderFactory.get_msr_reader(config)
        self.scheduler = _ReaderFactory.get_scheduler_monitor(config)
        self.disk_reader = _ReaderFactory.get_disk_reader(config)         # pid set later via set_workload_pid
        self._io_samples: list = []
        # Window contract: process and system CPU ticks, read at every boundary mark.
        from core.utils.proc_reader import CPUTicksSnapshot
        self.cpu_ticks = CPUTicksSnapshot(os.getpid())
 
        # Log which readers were selected (visible in --verbose mode)
        logger.info(
            "EnergyEngine readers: energy=%s cpu=%s thermal=%s mode=%s",
            self.energy_reader.get_name(),
            self.cpu_reader.get_name(),
            self.thermal_reader.get_name(),
            self._platform_caps.measurement_mode,
        )

        self.sensor.initialize()
        # --------------------------------------------------------------------
        # Load settings from config – handle both dict and object formats
        # --------------------------------------------------------------------
        experiment_settings = self.settings.get("experiment", {})
        measurement_settings = self.settings.get("measurement", {})

        # Convert to dictionary if they are objects
        if hasattr(experiment_settings, "__dict__"):
            experiment_settings = experiment_settings.__dict__
        if hasattr(measurement_settings, "__dict__"):
            measurement_settings = measurement_settings.__dict__

        # Core pinning (Req 1.15)
        self.pinned_cores = experiment_settings.get("pinned_cores", [0, 1])

        # Sampling rate (Req 1.46)
        self.sampling_rate_hz = measurement_settings.get("sampling_rate_hz", 100)

        # Idle baseline duration (Req 1.45) – used as default for the utility
        self.idle_baseline_seconds = measurement_settings.get("baseline_seconds", 5)

        # Cool‑down between runs (Req 3.5)
        self.cool_down_seconds = experiment_settings.get("cool_down_seconds", 30)

        # Create core pinner instance
        self.core_pinner = CorePinner(default_cores=self.pinned_cores)

        # Idle baseline storage (joules per second per domain)
        # This is stored as metadata only – NEVER applied to raw data
        self.idle_baseline: Optional[Dict[str, float]] = None

        # Measurement state
        self.measurement_id: Optional[str] = None
        self.start_time: Optional[float] = None
        self.start_readings: Dict[str, Any] = {}
        self.end_readings: Dict[str, Any] = {}
        self.measurement: Optional[RawEnergyMeasurement] = None

        # Sampling thread for high‑frequency data
        self._sampling_thread: Optional[threading.Thread] = None
        self._sampling_queue: queue.Queue = queue.Queue()
        self._sampling_active = False
        self._side_sampling_active = False       # IO + interrupt side-sampler (10Hz)
        self._side_sampling_thread = None
        msr_available = (
            hasattr(self.msr, "helper_available") and self.msr.helper_available
        ) or self.msr.rdmsr_available
        # ====================================================================
        # Thermal sampling (rate from config/sampling.yaml, THERMAL_ZONE)
        # ====================================================================
        self.thermal_queue = queue.Queue()
        self.thermal_sampling_active = False
        self.thermal_sampling_thread = None
        self.thermal_config = config.get("thermal", {})
        # sensor catalog of this machine (scripts/detect_thermal.py); per-run expected set
        self._catalog_sha = (config.get("thermal_sensors") or {}).get("catalog_sha256")
        self._signals_sha = (config.get("thermal_sensors") or {}).get("signals_sha256")
        self._nvml_signals = None            # created on first use (NVIDIA only)
        self._catalog_expected = None
        # rate comes from config/sampling.yaml (THERMAL_ZONE), never a silent default
        self._thermal_rate_info = self._thermal_rate_from_policy()
        self.thermal_rate_hz = self._thermal_rate_info["effective_hz"]
        self._thermal_stats = {}       # filled per measurement by the sampling thread

        # Web UI settings - multiple servers support
        webui_config = self.settings.get("webui", {})
        self.webui_enabled = webui_config.get("enabled", False)
        self.webui_servers = []

        if self.webui_enabled:
            for server in webui_config.get("servers", []):
                if server.get("active", False):
                    self.webui_servers.append(
                        {
                            "url": server["url"]
                            + server.get("api_endpoint", "/api/update"),
                            "name": server.get("name", "unknown"),
                            "timeout": webui_config.get("timeout_ms", 1) / 1000.0,
                        }
                    )

        self.current_run_id = None
        # C3 (G183): energy domain and source ids resolved once here, outside
        # every measurement window; start_measurement only reads the cache.
        self._energy_ids = self._prepare_energy_ids()

        logger.info(
            "EnergyEngine initialized, readers %s",
            {
                "rapl": self.rapl is not None,
                "perf": getattr(self.perf, 'perf_available', getattr(self.perf, '_available', False)),
                "turbostat": self._platform_caps.has_turbostat,
                "sensor": len(self.sensor.available_sensors) > 0,
                "msr": msr_available,
            },
        )

        
    def _start_thermal_sampling(self):
        """Start thermal sampling thread"""
        # fresh per-measurement counters for the THERMAL_ZONE sampler_stats row
        self._thermal_stats = {"ticks": 0, "emitted": 0, "empty": 0, "errors": 0,
                               "max_gap_ns": 0, "first_start_ns": None,
                               "last_start_ns": None}
        self._prepare_sensor_catalog()
        self.thermal_sampling_active = True
        self.thermal_sampling_thread = threading.Thread(
            target=self._thermal_sampling_loop
        )
        self.thermal_sampling_thread.daemon = True
        self.thermal_sampling_thread.start()

    def _thermal_rate_from_policy(self) -> Dict[str, Any]:
        """
        Thermal polling rate from the sampling policy (source THERMAL_ZONE).

        effective = min(requested, safe bound). The value-change probe is
        evidence only and is never used to set this rate (sampling_policy_v2).

        Returns:
            Dict with the rate fields of the THERMAL_ZONE sampler_stats row.
        """
        # local imports: the policy reads a file; keep engine import time unchanged
        from core.readers import sampling_policy as _sp
        from alems_sdk.measurement_schema import SOURCE_RATE_BOUNDS
        if "sampling_rate_hz" in self.thermal_config:
            # one source of truth for the rate; a settings value would hide the policy
            logger.warning("thermal.sampling_rate_hz=%s in settings is ignored; the rate "
                           "comes from config/sampling.yaml (%s)",
                           self.thermal_config.get("sampling_rate_hz"), _THERMAL_SOURCE)
        cfg = _sp.load_policy()
        bound = SOURCE_RATE_BOUNDS.get(_THERMAL_SOURCE)
        req = _sp.requested_hz(_THERMAL_SOURCE)
        eff = _sp.effective_hz(_THERMAL_SOURCE, bound, None)
        logger.info("thermal sampling: requested %.1f Hz, bound %s Hz, effective %.1f Hz",
                    req, bound, eff)
        return {"source": _THERMAL_SOURCE, "requested_hz": req, "probed_hz": None,
                "schema_max_hz": bound, "effective_hz": eff,
                "rate_limited": int(eff < req),
                "policy_version": str(cfg["version"]), "policy_sha256": cfg["_sha256"]}

    def _thermal_sampling_loop(self):
        """
        Thermal sampling thread at the policy rate (THERMAL_ZONE).

        Queue item (unchanged 6-tuple): (now, readings, throttle_detected,
        sample_start_ns, sample_end_ns, interval_ns); timestamps stay wall
        clock for backward compatibility.

        Scheduling uses the monotonic clock and a fixed step, so read time does
        not accumulate as drift. After a stall longer than one interval the
        schedule restarts from now; the gap is kept in max_gap_ns, not hidden
        by a burst of late reads.
        """
        interval_s = 1.0 / self.thermal_rate_hz
        next_due = time.monotonic()
        while self.thermal_sampling_active:
            wait = next_due - time.monotonic()
            if wait > 0:
                time.sleep(min(0.05, wait))   # short sleeps so a stop is seen quickly
                continue
            self._thermal_tick()
            next_due += interval_s
            if time.monotonic() - next_due > interval_s:
                next_due = time.monotonic() + interval_s

    def _thermal_tick(self) -> None:
        """
        One thermal read: queue the 6-tuple and update THERMAL_ZONE counters.

        A failed read is counted and logged and the thread keeps running
        (previously an exception here ended the thread silently).
        """
        st = self._thermal_stats
        st["ticks"] += 1
        now = time.time()
        sample_start_ns = time.time_ns()
        try:
            readings = self.sensor.read_all_thermal()
        except Exception as exc:
            st["errors"] += 1
            logger.warning("thermal read failed (tick %d): %s", st["ticks"], exc)
            return
        readings = self._fill_cpu_package(readings)
        if not readings:
            st["empty"] += 1                  # still queued, as before
        catalog = self._catalog_readings()    # same tick: inside the sample's start/end
        throttle_detected = self._thermal_throttled(readings)
        sample_end_ns = time.time_ns()
        if st["last_start_ns"] is None:
            st["first_start_ns"] = sample_start_ns
        else:
            st["max_gap_ns"] = max(st["max_gap_ns"], sample_start_ns - st["last_start_ns"])
        st["last_start_ns"] = sample_start_ns
        st["emitted"] += 1
        # 11-tuple: the 6 earlier fields, catalog values, quality, catalog hash,
        # then signals and signal catalog hash (signals read after the temperatures)
        self.thermal_queue.put((now, readings, throttle_detected,
                                sample_start_ns, sample_end_ns,
                                sample_end_ns - sample_start_ns) + catalog
                               + (self._signal_readings(), self._signals_sha))

    def _platform_reader(self):
        """The platform thermal reader, initialised once (the harness may have swapped self.sensor)."""
        reader = self._platform_thermal
        if reader is not self.sensor and not self._platform_ready:
            init = getattr(reader, "initialize", None)
            if callable(init):
                init()
        self._platform_ready = True
        return reader

    def _fill_cpu_package(self, readings):
        """
        cpu_temp from the platform reader when the zone reader has none.

        On AMD the CPU sensor is hwmon k10temp, not a thermal zone, so the zone
        reader returns cpu_temp None for every sample. The platform reader's CPU
        package value is used instead; nothing is invented when it has none.
        """
        if (readings or {}).get("cpu_temp") is not None or self._platform_thermal is self.sensor:
            return readings
        try:
            pkg = (self._platform_reader().read_all_thermal() or {}).get("cpu_package")
        except Exception as exc:
            logger.debug("platform CPU temperature read failed: %s", exc)
            return readings
        if pkg is None:
            return readings
        out = dict(readings or {})
        out["cpu_temp"] = pkg
        out["package_celsius"] = pkg
        return out

    def _signal_readings(self):
        """{signal id: {"value", "status"}} from the platform reader and NVML; None when there are none."""
        if self._nvml_signals is None:
            from core.readers.nvml_signals import NvmlSignals
            self._nvml_signals = NvmlSignals()
        out = {}
        for src in (self._platform_reader(), self._nvml_signals):
            try:
                got = src.read_signals() or {}
            except Exception as exc:              # a signal source must never stop sampling
                logger.debug("signal read failed (%s): %s", type(src).__name__, exc)
                continue
            out.update({k: {"value": v.get("value"), "status": v.get("status") or "UNAVAILABLE"}
                        for k, v in got.items()})
        return out or None

    def _prepare_sensor_catalog(self) -> None:
        """
        Expected catalog sensors of this measurement: what the current thermal
        reader describes as read by itself. None (no catalog columns) when the
        reader cannot describe its sensors; the legacy readings are unaffected.
        """
        from alems_sdk.thermal_catalog import catalog_sha256, expected_ids
        try:
            # the factory reader (ARMThermalReader on GB10, IOKit on macOS) knows every
            # catalog sensor; self.sensor serves only the legacy readings
            self._catalog_reader = self._platform_reader()
            descs = self._catalog_reader.describe_sensors()
            self._catalog_expected = expected_ids(descs, self._catalog_reader.get_name()) or None
            if self._catalog_expected and not self._catalog_sha:      # no installed list: name the live one
                self._catalog_sha = catalog_sha256(descs)
            logger.info("sensor catalog for this run: %s, %d expected",
                        type(self._catalog_reader).__name__, len(self._catalog_expected or []))
        except Exception as exc:                 # describing must never stop sampling
            logger.warning("sensor catalog unavailable for this run: %s", exc)
            self._catalog_expected = None

    def _catalog_readings(self) -> tuple:
        """(values, quality, catalog hash) for the expected sensors; Nones without a catalog."""
        if not self._catalog_expected:
            return (None, None, None)
        from alems_sdk.thermal_catalog import sensor_quality
        try:
            values = self._catalog_reader.read_sensors() or {}
        except Exception as exc:
            logger.debug("catalog read failed: %s", exc)
            values = {}
        vals, qual = sensor_quality(values, self._catalog_expected)
        return (vals, qual, self._catalog_sha)

    def _thermal_throttled(self, readings) -> bool:
        """
        True if any role reading is above its throttle threshold (rule unchanged).

        Accepts throttle_thresholds as a property or a method.
        """
        thresholds = getattr(self.sensor, "throttle_thresholds", None)
        if callable(thresholds):
            thresholds = thresholds()
        if not thresholds or not isinstance(readings, dict):
            return False
        for role, temp in readings.items():
            limit = thresholds.get(role)
            if temp and limit and temp > limit:
                return True
        return False

    def _record_thermal_sampler_stats(self) -> None:
        """
        Add one THERMAL_ZONE entry to last_sampler_stats (table sampler_stats).

        achieved_hz = (emitted - 1) / span, as for energy sources; None with
        fewer than two samples. If no energy entry exists, the 'none' marker
        is kept so invariant S2 still flags the missing energy stats.
        """
        st = self._thermal_stats or {}
        if not st.get("ticks"):
            return                            # sampling did not run this measurement
        entry = dict(self._thermal_rate_info)
        first, last = st.get("first_start_ns"), st.get("last_start_ns")
        span_s = (last - first) / 1e9 if first is not None and last is not None else 0.0
        for key in ("ticks", "emitted", "empty", "errors", "max_gap_ns"):
            entry[key] = st.get(key)
        entry["late_join"] = bool(st.get("late_join"))
        entry["achieved_hz"] = (st["emitted"] - 1) / span_s if span_s > 0 else None
        stats = getattr(self, "last_sampler_stats", None)
        if not isinstance(stats, list) or not stats:
            stats = [{"source": "none"}]
        stats.append(entry)
        self.last_sampler_stats = stats
        logger.info("thermal sampler stats: %s", entry)

    def _stop_thermal_sampling(self):
        """
        Stop thermal sampling, collect queued samples, record THERMAL_ZONE stats.

        Returns:
            List of queued 6-tuples (format unchanged).
        """
        self.thermal_sampling_active = False
        if self.thermal_sampling_thread:
            self.thermal_sampling_thread.join(timeout=2)
            if self.thermal_sampling_thread.is_alive():
                self._thermal_stats["late_join"] = True
                logger.error("thermal sampling thread did not stop within 2 s")

        # Collect any remaining samples
        thermal_samples = []
        while not self.thermal_queue.empty():
            thermal_samples.append(self.thermal_queue.get())
        self._record_thermal_sampler_stats()
        return thermal_samples

    # ------------------------------------------------------------------------
    # Core pinning (Req 1.15)
    # ------------------------------------------------------------------------
    def pin_cores(self, cores: Optional[List[int]] = None) -> None:
        """
        Pin the current process to specific CPU cores.

        Args:
            cores: List of core indices. If None, uses the configured default.

        Req 1.15: Physical Core Affinity – eliminates noise from thread migration.
        """
        if cores is None:
            cores = self.pinned_cores
        self.core_pinner.pin_to_cores(cores)
        logger.info("pinned to cores %s", cores)

    # ------------------------------------------------------------------------
    # Idle baseline measurement (Req 1.45) – uses research‑grade utility
    # ------------------------------------------------------------------------
    def measure_idle_baseline(
        self,
        duration_seconds: int = 10,
        num_samples: int = 10,
        pre_wait_seconds: int = 10,
        force_remeasure: bool = False,
        measure_gpu: bool = True,
    ) -> BaselineMeasurement:
        """
        Measure system idle energy baseline.

        Returns None immediately on platforms where energy_measurement != direct.
        Modeled and unavailable energy tiers have no idle power to subtract.
        baseline_id will be None in the runs table for these platforms.
        """
        energy_tier = self.config.get("energy_measurement", "unavailable")
        if energy_tier != "direct":
            logger.info(
                f"Baseline measurement skipped — energy_measurement={energy_tier}. "
                f"No direct energy counter available on this platform."
            )
            return None

        # Measure baseline using utility (returns BaselineMeasurement object)
        logger.debug("force_remeasure: %s", force_remeasure)
        baseline = measure_baseline(
            energy_reader=self.rapl,      # self.rapl IS SPBMEnergyReader on GN100 — factory set this
            core_pinner=self.core_pinner,
            duration_seconds=duration_seconds,
            num_samples=num_samples,
            pre_wait_seconds=pre_wait_seconds,
            pin_cores=self.pinned_cores,
            force_remeasure=force_remeasure,
            measure_gpu=measure_gpu,
            # cache_file not passed — uses DEFAULT_CACHE_FILE from get_baseline_cache_path()
            # which resolves ALEMS_DATA_ROOT + hostname on GN100 (Layer 1)
            # yaml cache_file is Layer 2 fallback — already consumed by get_baseline_cache_path()
        )


        # DEBUG: Object ID after measure_baseline
        logger.debug("baseline object id after measure_baseline: %s", id(baseline))
        logger.debug("baseline metadata after measure_baseline: %s", baseline.metadata)

        # Update baseline_id with PID to ensure uniqueness
        baseline.baseline_id = f"baseline_{int(time.time())}_{os.getpid()}"
        baseline.timestamp = time.time()

        # DEBUG: Object ID after updates
        logger.debug("baseline object id after updates: %s", id(baseline))
        logger.debug("baseline metadata after updates: %s", baseline.metadata)
        logger.debug("baseline attributes: %s", baseline.__dict__)

        self.idle_baseline = baseline
        return baseline

    # ------------------------------------------------------------------------
    # High‑frequency sampling (Req 1.46)
    # ------------------------------------------------------------------------
    def _sampling_loop(self) -> None:
        """
        Background thread: sample RAPL energy at configured rate (default 100Hz).
 
        Chunk 2 final:
            - Stores sample_start_ns + sample_end_ns explicitly (raw layer)
            - timestamp_ns = sample_end_ns for backward compatibility
            - interval_ns stored for verification (= end - start)
            - Uses self.energy_reader (Chunk 1 factory reader)
            - Fixes duplicate sample_counter increment bug
            - Keeps old delta fields (pkg_energy_uj etc) for backward compat
        """
        interval       = 1.0 / self.sampling_rate_hz   # seconds between samples
        next_sample    = time.time()
        sample_counter = 0
 
        while self._sampling_active:
            try:
                # --------------------------------------------------------
                # Read START — raw cumulative RAPL counters + timestamp
                # --------------------------------------------------------
                sample_start_ns = time.time_ns()
                start_readings  = self.energy_reader.read_energy_uj()
 
                # Sleep until next scheduled sample time
                next_sample += interval
                sleep_time   = next_sample - time.time()
                if sleep_time > 0:
                    time.sleep(sleep_time)
 
                # --------------------------------------------------------
                # Read END — raw cumulative RAPL counters + timestamp
                # --------------------------------------------------------
                sample_end_ns = time.time_ns()
                end_readings  = self.energy_reader.read_energy_uj()
                interval_ns   = sample_end_ns - sample_start_ns
 
                # --------------------------------------------------------
                # Extract per-domain values
                # Domain names from hw_config: 'package-0', 'core', 'uncore'
                # --------------------------------------------------------
                pkg_start    = start_readings.get("package-0", 0)
                pkg_end      = end_readings.get("package-0",   0)
                core_start   = start_readings.get("core",      0)
                core_end     = end_readings.get("core",        0)
                dram_start   = start_readings.get("dram",      0)
                dram_end     = end_readings.get("dram",        0)
                uncore_start = start_readings.get("uncore",    0)
                uncore_end   = end_readings.get("uncore",      0)
 
                # --------------------------------------------------------
                # Build sample dict
                # timestamp_ns = sample_end_ns (backward compat alias)
                # --------------------------------------------------------
                sample = {
                    # Backward compat — timestamp_ns = end time
                    "timestamp_ns":    sample_end_ns,
                    # Explicit start/end (Option 2 — raw layer)
                    "sample_start_ns": sample_start_ns,
                    "sample_end_ns":   sample_end_ns,
                    "interval_ns":     interval_ns,
                    # Raw RAPL counter values per domain
                    "pkg_start_uj":    pkg_start,
                    "pkg_end_uj":      pkg_end,
                    "core_start_uj":   core_start,
                    "core_end_uj":     core_end,
                    "dram_start_uj":   dram_start,
                    "dram_end_uj":     dram_end,
                    "uncore_start_uj": uncore_start,
                    "uncore_end_uj":   uncore_end,
                    # Old delta fields — backward compatibility
                    "pkg_energy_uj":    max(0, pkg_end    - pkg_start),
                    "core_energy_uj":   max(0, core_end   - core_start),
                    "dram_energy_uj":   max(0, dram_end   - dram_start),
                    "uncore_energy_uj": max(0, uncore_end - uncore_start),
                }
 
                # --------------------------------------------------------
                # Put into queue — drop oldest if full (non-blocking)
                # --------------------------------------------------------
                try:
                    self._sampling_queue.put_nowait(sample)
                except queue.Full:
                    try:
                        self._sampling_queue.get_nowait()   # drop oldest
                        self._sampling_queue.put_nowait(sample)
                    except queue.Empty:
                        pass
 
                # --------------------------------------------------------
                # Sample interrupts every 10th iteration (10Hz)
                # Single increment — fixes old double-increment bug
                # --------------------------------------------------------
                sample_counter += 1
 
                if self.collect_interrupt_samples and sample_counter % 10 == 0:
                    self.scheduler.sample_interrupts()
                    # Chunk 12: disk I/O sample at same 10Hz cadence
                    io_s = self.disk_reader.sample()
                    if io_s:
                        self._io_samples.append(io_s)
 
                # --------------------------------------------------------
                # Web UI telemetry — best-effort, never crashes loop
                # --------------------------------------------------------
                if self.webui_enabled and self.current_run_id and self.webui_servers:
                    for server in self.webui_servers:
                        try:
                            cpu_data = {}
                            if hasattr(self, "turbostat") and self.turbostat:
                                if hasattr(self.turbostat, "get_latest_sample"):
                                    cpu_data = self.turbostat.get_latest_sample() or {}
 
                            irq_rate = 0
                            if hasattr(self, "scheduler") and self.scheduler:
                                irq_rate = getattr(
                                    self.scheduler,
                                    "get_current_interrupt_rate",
                                    lambda: 0,
                                )()
                        except Exception:
                            pass    # web UI errors never crash sampling loop
 
            except Exception as e:
                logger.error("Sampling loop error: %s", e)
                time.sleep(0.01)    # brief pause to avoid tight error loop


        
    def _start_sampling(self) -> None:
        """Start the high‑frequency sampling thread."""
        self._start_thermal_sampling()
        if self._sampling_thread and self._sampling_thread.is_alive():
            logger.warning("Sampling already active")
            return
        self._sampling_run_start_time = time.time()
        self._sampling_active = True
        self._sampling_thread = threading.Thread(
            target=self._sampling_loop, name="EnergyEngine-Sampler", daemon=True
        )
        self._sampling_thread.start()
        logger.debug("started high frequency sampling")

    def _stop_sampling(self) -> List[tuple]:
        """Stop sampling and retrieve all collected samples."""
        self._sampling_active = False

        if self._sampling_thread:
            self._sampling_thread.join(timeout=2.0)

        samples = []
        while not self._sampling_queue.empty():
            try:
                samples.append(self._sampling_queue.get_nowait())
            except queue.Empty:
                break

        logger.info("high frequency samples collected: %d", len(samples))
        return samples

    def set_workload_pid(self, pid: int) -> None:
        """Set PID for per-process tick tracking in interrupt sampler."""
        self._workload_pid = pid
        self.disk_reader.pid = pid
        self.cpu_ticks.pid = pid


    def _prepare_energy_ids(self):
        """
        Resolve (domain_id_cache, source_id) once, before any measurement.

        Same lookups and fallbacks as before C3; only the moment changes.

        Returns:
            Tuple (dict canonical_name -> domain_id, int source_id); ({}, 1)
            when the reader has no domains or its schema is unavailable.
        """
        try:
            schema = self.energy_reader.get_measurement_schema()
        except Exception as e:
            logger.warning("energy schema unavailable at construction: %s", e)
            return {}, 1
        if not schema.domains:
            return {}, 1
        return self._resolve_domain_id_cache(schema), self._resolve_source_id(schema)

    def _resolve_domain_id_cache(self, schema) -> dict:
        """
        Build canonical_name -> domain_id from energy_domains table.
        Opens short-lived read-only connection — closed immediately after query.
        Called once at construction (C3), never inside a measurement window.
        """
        import sqlite3
        try:
            from core.storage.resolver import caller_store as get_alems_db_path
            db_path = get_alems_db_path()   # resolves via ~/.alemsrc + socket.gethostname()
            conn = sqlite3.connect(db_path, timeout=5)
            cur = conn.execute("SELECT name, domain_id FROM energy_domains")
            result = {row[0]: row[1] for row in cur.fetchall()}
            conn.close()                   # closed immediately — no lock held
            return result
        except Exception as e:
            logger.warning("_resolve_domain_id_cache failed: %s", e)
            return {}

    def _resolve_source_id(self, schema) -> int:
        """
        Look up source_id for this reader's source name in energy_sources table.
        Opens short-lived read-only connection — closed immediately after query.
        Returns 1 (RAPL) as safe fallback — never crashes.
        """
        import sqlite3
        try:
            from core.storage.resolver import caller_store as get_alems_db_path
            db_path = get_alems_db_path()   # resolves via ~/.alemsrc + socket.gethostname()
            conn = sqlite3.connect(db_path, timeout=5)
            cur = conn.execute(
                "SELECT source_id FROM energy_sources WHERE name = ?",
                (schema.source,),
            )
            row = cur.fetchone()
            conn.close()                   # closed immediately — no lock held
            return row[0] if row else 1
        except Exception as e:
            logger.warning("_resolve_source_id failed: %s", e)
            return 1
    # ------------------------------------------------------------------------
    # Measurement session management
    # ------------------------------------------------------------------------

    def _side_sampling_loop(self) -> None:
        """
        10Hz side-sampler for IO and interrupt sampling.
        Runs alongside EnergyCollector — replaces piggy-backed sampling
        that was inside _sampling_loop before 16B3 deleted it.
        PAC-2: never crashes — logs and continues on any error.
        """
        interval = 0.1   # 10Hz — same cadence as old _sampling_loop side effects
        next_tick = time.monotonic() + interval
        while self._side_sampling_active:
            now = time.monotonic()
            sleep_s = next_tick - now
            if sleep_s > 0:
                time.sleep(sleep_s)
            next_tick += interval
            try:
                # IO sample — disk read/write bytes delta
                if self.collect_interrupt_samples:
                    self.scheduler.sample_interrupts()
                io_s = self.disk_reader.sample()
                if io_s:
                    self._io_samples.append(io_s)
            except Exception as e:
                logger.error("_side_sampling_loop error: %s", e)
                time.sleep(0.01)

    def _snapshot_readers(self):
        """Readers held by the engine that declare the snapshot window kind (energy counter excluded)."""
        found, seen = [], set()
        for name, obj in vars(self).items():
            if name.startswith("_") or obj is getattr(self, "rapl", None) or id(obj) in seen:
                continue
            if getattr(obj, "WINDOW_KIND", None) == "snapshot" and callable(getattr(obj, "snapshot", None)):
                found.append((name, obj))
                seen.add(id(obj))   # aliases (perf/cpu_reader, sensor/thermal_reader) read once
        return found

    def _read_snapshots(self):
        """One observation per snapshot reader, with its own read interval (perf ns)."""
        observations = {}
        for name, reader in self._snapshot_readers():
            started = time.perf_counter_ns()
            try:
                values = reader.snapshot()
            except Exception as exc:   # a reader must not raise; never let one break a mark
                logger.warning("snapshot of %s failed: %s", name, exc)
                values = None
            observations[name] = {"values": values, "obs_start_ns": started,
                                  "obs_end_ns": time.perf_counter_ns()}
        return observations

    def _stamp(self, mark, with_wall):
        """Stamp the boundary instant on the perf clock (and wall clock when asked)."""
        mark["perf_ns"] = time.perf_counter_ns()
        if with_wall:
            mark["wall_ns"] = time.time_ns()

    def _mark(self, name, with_wall=False, closing=False):
        """
        Record one boundary.

        Opening boundaries (before, t0): snapshots, then the energy counter, then the
        stamp, so the counter is read closest to the instant the workload starts.
        Closing boundaries (t1, after): the stamp, then the energy counter, then the
        snapshots. Slow snapshot reads therefore never fall inside the task window.
        """
        mark = {}
        if closing:
            self._stamp(mark, with_wall)
            mark["read"] = self.rapl.read_energy()
            mark["gpu_uj"] = ReaderFactory.get_gpu_energy_uj(self.rapl)   # None where no GPU counter
            mark["snapshots"] = self._read_snapshots()
        else:
            mark["snapshots"] = self._read_snapshots()
            mark["read"] = self.rapl.read_energy()
            mark["gpu_uj"] = ReaderFactory.get_gpu_energy_uj(self.rapl)   # None where no GPU counter
            self._stamp(mark, with_wall)
        self._bounds[name] = mark
        return mark["read"]

    def window_values(self, reader_name):
        """
        Window values of one snapshot reader, per declared metric.

        Cumulative metrics: {"pre", "task", "post"} as WindowValue (alems_sdk.window).
        Other metrics: {"at_t0", "at_t1"} observed values.
        """
        from alems_sdk.window import cumulative_delta, CUMULATIVE
        bounds = getattr(self, "_bounds", {})
        reader = getattr(self, reader_name, None)
        rollover = getattr(reader, "ROLLOVER", {}) or {}

        def observed(mark, metric):
            obs = bounds.get(mark, {}).get("snapshots", {}).get(reader_name, {})
            return (obs.get("values") or {}).get(metric)

        spans = (("pre", "before", "t0"), ("task", "t0", "t1"), ("post", "t1", "after"))
        result = {}
        for metric, rep in (getattr(reader, "METRICS", {}) or {}).items():
            if rep == CUMULATIVE:
                result[metric] = {w: cumulative_delta(observed(a, metric), observed(z, metric),
                                                      rollover.get(metric)) for w, a, z in spans}
            else:
                result[metric] = {"at_t0": observed("t0", metric), "at_t1": observed("t1", metric)}
        return result

    def mark_before(self):
        """C(before): first boundary of a run; clears the previous run's marks."""
        self._bounds = {}
        return self._mark("before", with_wall=True)

    def mark_task_start(self):
        """C(t0): immediately before the workload starts."""
        return self._mark("t0", with_wall=True)

    def mark_task_end(self):
        """C(t1): immediately after the workload returns or raises."""
        return self._mark("t1", with_wall=True, closing=True)

    def mark_after(self):
        """C(after): last boundary of a run, after the collectors stop."""
        return self._mark("after", with_wall=True, closing=True)

    def boundaries(self):
        """
        The four boundary reads and stamps, with the durations between them.

        Durations come from the same stamps as the energy: pre = t0 − before,
        task = t1 − t0, post = after − t1. A duration is None when either of its
        boundaries was not marked.
        """
        b = getattr(self, "_bounds", {})

        def span(a, z):
            if a in b and z in b:
                return (b[z]["perf_ns"] - b[a]["perf_ns"]) / 1e9
            return None

        return {
            "reads": {k: v["read"] for k, v in b.items()},
            "gpu_reads": {k: v.get("gpu_uj") for k, v in b.items()},   # GPU counter at each mark
            "before_ns": b.get("before", {}).get("wall_ns"),
            "after_ns": b.get("after", {}).get("wall_ns"),
            "t0_ns": b.get("t0", {}).get("wall_ns"),
            "t1_ns": b.get("t1", {}).get("wall_ns"),
            "t0_perf_ns": b.get("t0", {}).get("perf_ns"),
            "t1_perf_ns": b.get("t1", {}).get("perf_ns"),
            "pre_s": span("before", "t0"),
            "task_s": span("t0", "t1"),
            "post_s": span("t1", "after"),
        }

    def start_measurement(self) -> str:
        """
        Start a new measurement session.

        This method:
        1. Captures snapshot values (RAPL, scheduler)
        2. Starts continuous readers (perf, turbostat)
        3. Starts high-frequency sampling
        """
        self.measurement_id = f"meas_{int(time.time())}_{os.getpid()}"
        self.start_time = time.time()

        # Pin to dedicated cores first
        self.pin_cores()

        # ====================================================================
        # STEP 1: Snapshot readers - capture START values
        # ====================================================================
        # tm0: the energy window opens at the start read (wall for joins, monotonic for durations).
        self.tm0_ns, self.tm0_mono_ns = time.time_ns(), time.monotonic_ns()
        self.tm1_ns, self.tm1_mono_ns = None, None
        rapl_start = self.rapl.read_energy()
        energy_start = self.rapl.read_normalized()
        self.scheduler_start = self.scheduler.read_all()

        self._start_thermal_sampling()

        # ====================================================================
        # Capture MSR thermal snapshot at START
        # ====================================================================
        msr_thermal_start = None
        msr_available = (
            hasattr(self.msr, "helper_available") and self.msr.helper_available
        ) or self.msr.rdmsr_available
        if hasattr(self, "msr") and msr_available:
            try:
                msr_thermal_start = self.msr.snapshot_thermal_state()
                # BUG-05 fix: snapshot_thermal_state() legitimately returns
                # None (AMD vendor gate, or both MSR reads failed) — guard
                # before subscripting instead of crashing on any platform.
                if msr_thermal_start is not None:
                    # Inside the gate: buffered, formatted after t1 (master 5.2a).
                    logger.info(
                        "msr thermal start package %s core %s",
                        msr_thermal_start["package"], msr_thermal_start["core"],
                    )
                    logger.debug("msr thermal start: %s", msr_thermal_start)
            except Exception as e:
                logger.warning("could not capture start msr thermal: %s", e)

        # GPU PP1 start counter — None on non-Tiger-Lake platforms
        gpu_start_uj = ReaderFactory.get_gpu_energy_uj(self.rapl)
        self.start_readings = {
            "rapl":         rapl_start,
            "energy_start": energy_start,   # NormalizedEnergyReading at window start
            "scheduler":    self.scheduler_start,
            "sensor":       self.sensor.read_temperatures(),
            "msr_thermal":  msr_thermal_start,
            "gpu_uj":       gpu_start_uj,
        }
        # SPEC_SPBM_FULL_TELEMETRY: firmware power limits, captured once
        # per run (not per-tick). None on non-SPBM platforms — read_power_limits
        # only exists on SPBMEnergyReader, not the generic EnergyReaderABC
        # interface, so this must be guarded.
        self.power_limits_snapshot = None
        if hasattr(self.energy_reader, "read_power_limits"):
            try:
                self.power_limits_snapshot = self.energy_reader.read_power_limits()
            except Exception as e:
                logger.warning("start_measurement: read_power_limits failed: %s", e)
                self.power_limits_snapshot = None
        # ====================================================================
        # Capture C-state counters at START
        # ====================================================================
        if hasattr(self, "msr") and self.msr:
            self.msr._cstate_start = self.msr.snapshot_cstate_counters()
            logger.debug(f"C-state start: {self.msr._cstate_start}")
        # ====================================================================
        # STEP 2: Start continuous readers
        # ====================================================================
        # perf: attach to task process pid so counters measure actual work
        # _workload_pid set by harness via set_workload_pid() before this call
        if self._platform_caps.has_perf:
            self.perf.start_process_measurement(pid=self._workload_pid)

        # turbostat: continuous sampling at the same rate as RAPL
        # <-- NEW: Compute interval in milliseconds from sampling_rate_hz
        interval_ms = (
            int(1000 / self.sampling_rate_hz) if self.sampling_rate_hz > 0 else 100
        )
        # <-- MODIFIED: Pass interval_ms to start_monitoring (new signature)
        if self._platform_caps.has_turbostat:
            self.turbostat.start_monitoring(interval_ms=interval_ms)
        elif self._platform_caps.arch == "aarch64" and self._platform_caps.has_arm_pmu:
            # ARM: ARMCPUFreqReader is the turbostat equivalent — start unconditionally
            self.turbostat.start_monitoring(interval_ms=interval_ms)
        elif self.turbostat.is_available():
            # Darwin: IOReportCPUFreqReader — start unconditionally when available
            self.turbostat.start_monitoring(interval_ms=interval_ms)

        # B9: GPU sampling first; start() waits for a valid DCGM reading, so the
        # energy window opens with the GPU counter already live (no start loss).
        # GPUCollector.start() is no-op if no backend available (PAC-4 compliant)
        self.gpu_collector.start()
        # Traffic readers after the GPU sampler: both live before the window opens
        self.traffic_collector.start()
        # EnergyCollector: generic loop replacing _sampling_loop + SPBMSampler (16B3)
        try:
            schema = self.energy_reader.get_measurement_schema()
            if schema.domains:
                # C3: ids resolved at construction; no store access in the window.
                domain_id_cache, source_id = self._energy_ids
                adapters = [NormalizedWriter(source_id, domain_id_cache)]
                if schema.source == "RAPL":
                    adapters.append(LegacyWriter())
                self._energy_collector = EnergyCollector(
                    reader=self.energy_reader,
                    adapters=adapters,
                    run_id=self.current_run_id,
                    source_id=source_id,
                )
                self._energy_collector.start()
            else:
                logger.info("start_measurement: empty schema — EnergyCollector not started")
                self._energy_collector = None
        except Exception as e:
            logger.warning("EnergyCollector start failed (PAC-2): %s", e)
            self._energy_collector = None
        # GPU energy sampling started above, before the EnergyCollector (B9)
        # SPEC_03A: NIC byte counter sampling at 100Hz
        try:
            self._nic_collector = NICCollector(run_id=self.current_run_id)
            self._nic_collector.start()
        except Exception as e:
            logger.warning("NICCollector start failed (PAC-4): %s", e)
            self._nic_collector = None
        # PowerRailSampler: 10 SPBM power rails — GN100 only (16B1)
        if self.power_rail_sampler:
            self.power_rail_sampler.start()        
        if self.collect_interrupt_samples:
            self.scheduler.start_interrupt_sampling(pid=self._workload_pid)
        
        self._io_samples = []
        self.disk_reader._last = None          # reset delta baseline
        self.disk_reader.device = self.disk_reader._detect_device()
        # Start 10Hz side-sampler for IO and interrupt sampling
        # Replaces the piggy-backed sampling that was in _sampling_loop (pre-16B3)
        self._side_sampling_active = True
        self._side_sampling_thread = threading.Thread(
            target=self._side_sampling_loop,
            name="EnergyEngine-SideSampler",
            daemon=True,
        )
        self._side_sampling_thread.start()
        logger.debug("started measurement %s", self.measurement_id)
        return self.measurement_id

    def _compute_gpu_total(
            self, gpu_start: Optional[int], gpu_end: Optional[int]
        ) -> Optional[int]:
            """
            Compute GPU total energy delta for a run.
            Returns None if either counter unavailable — never returns zero for missing.
            Args:
                gpu_start: MSR 0x641 value in µJ at run start, or None
                gpu_end:   MSR 0x641 value in µJ at run end, or None
            Returns:
                Delta in µJ as int, or None if unavailable.
            """
            if gpu_start is None or gpu_end is None:
                return None
            # Guard against counter wraparound (unlikely over a single run)
            if gpu_end < gpu_start:
                logger.warning("GPU MSR counter wraparound detected — returning None")
                return None
            return gpu_end - gpu_start


    def _is_idle_gpu_sample(self, sample):
        # type: (Any) -> Optional[bool]
        """
        Idle classification for one GPU sample, based on whatever activity
        signal is actually available on this platform today. On GN100,
        DCGM only reports util_gpu_pct (confirmed: read_signals() queries
        DCGM fields 203 and 150 only, no memory utilization or clock
        signal), so idle is util_gpu_pct == 0. This is a platform-specific
        instantiation of "classified idle by the GPU activity signal
        available on this platform," not a hardcoded universal rule — a
        future platform or backend reporting fractional or multi-signal
        utilization gets its own definition here, the formula that
        consumes this does not change.
 
        Returns None when the signal itself wasn't read this sample
        (a DCGM read failure on that one sample), meaning unknown, not
        idle and not active — excluded from classification entirely
        rather than guessed.
        """
        if sample.util_gpu_pct is None:
            return None
        return sample.util_gpu_pct == 0.0
 
    def _resolve_gpu_dynamic_local_uj(self, gpu_samples):
        # type: (List[Any]) -> Tuple[Optional[int], Optional[float]]
        """
        Run-local adaptive GPU dynamic energy. Primary method for
        gpu_dynamic_energy_uj — core/analysis/energy_analyzer.py falls
        back to the external idle-calibration baseline only when this
        returns (None, None).
 
            P_idle    = median(P_i | sample classified idle in this run)
            E_dynamic = sum_i max(P_i - P_idle, 0) * dt_i
 
        Idle power is estimated from this run's own idle-classified
        samples, not a separately-measured calibration baseline, removing
        thermal drift, clock drift, and background load differences
        between calibration time and run time. Median chosen over mean:
        idle samples occasionally contain scheduler noise or telemetry
        jitter, median gives a robust estimator of steady-state idle
        power.
 
        Power is derived from energy_uj / interval_ns directly, not the
        power_mw field — confirmed empty on every DCGM-backed sample on
        GN100 in real data, not populated by this backend.
 
        Returns (None, None) if this run has zero idle-classified
        samples — GPU active the entire run, no local idle reference
        available, caller falls back to external calibration.
        """
        if not gpu_samples:
            return None, None
 
        sample_powers = []
        for s in gpu_samples:
            if s.energy_uj is None or not s.interval_ns or s.interval_ns <= 0:
                continue
            power_w = (s.energy_uj / 1_000_000) / (s.interval_ns / 1_000_000_000)
            sample_powers.append((s, power_w))
 
        if not sample_powers:
            return None, None
 
        idle_powers = [
            p for s, p in sample_powers
            if self._is_idle_gpu_sample(s) is True
        ]
        if not idle_powers:
            return None, None
 
        idle_power_w = statistics.median(idle_powers)
 
        window = self._task_window_ns()
        dynamic_uj = 0.0
        for s, power_w in sample_powers:
            residual_w  = max(power_w - idle_power_w, 0.0)
            if window:   # only the part of the sample inside [t0, t1)
                overlap_ns = max(0, min(s.sample_end_ns, window[1]) - max(s.sample_start_ns, window[0]))
                duration_s = overlap_ns / 1_000_000_000
            else:
                duration_s = s.interval_ns / 1_000_000_000
            dynamic_uj += residual_w * duration_s * 1_000_000
 
        return int(dynamic_uj), idle_power_w
 
    def _resolve_cpu_dynamic_local_uj(self):
        # type: () -> Tuple[Optional[int], Optional[float]]
        """
        Run-local adaptive CPU/package dynamic energy, mirroring
        _resolve_gpu_dynamic_local_uj. Primary method for the CPU-side
        idle/dynamic split — core/analysis/energy_analyzer.py falls back
        to the external idle-calibration baseline (idle_baselines table)
        only when this returns (None, None).

            P_idle    = median(P_i | sample classified idle in this run)
            E_dynamic = sum_i max(P_i - P_idle, 0) * dt_i

        Idle power is estimated from this run's own samples, not a
        separately-measured calibration baseline, removing thermal
        drift, clock drift, and background-load differences between
        calibration time and run time — same rationale as the GPU
        method (see BUG_SPEC_CPU_BASELINE_STALE_CALIBRATION.md).

        Currently sourced only from IOKitPowerReader.get_samples_since()
        on macOS, since cpu_samples (turbostat) is x86-only and ARM
        writes a single summary row per run with no intra-run
        granularity. Returns (None, None) on any platform/reader
        without a compatible sample source, so callers safely fall
        back to the existing external baseline everywhere else.

        Idle classification threshold: samples below the 10th
        percentile of this run's own CPU power readings are treated as
        idle. Chosen as a percentile rather than a fixed mW threshold
        because absolute idle power varies across Apple Silicon SKUs;
        revisit if empirical data shows this percentile is unstable.
        """
        reader = getattr(self, "energy_reader", None)
        if reader is None or not hasattr(reader, "get_samples_since"):
            return None, None

        start_time = getattr(self, "_sampling_run_start_time", None)
        if start_time is None:
            return None, None

        samples = reader.get_samples_since(start_time)
        cpu_powers_w = [
            s["cpu_mw"] / 1000.0
            for s in samples
            if s.get("cpu_mw") is not None and s.get("dt_s", 0) > 0
        ]
        if not cpu_powers_w:
            return None, None

        sorted_powers = sorted(cpu_powers_w)
        idle_cutoff_idx = max(0, int(len(sorted_powers) * 0.10) - 1)
        idle_threshold_w = sorted_powers[idle_cutoff_idx]
        idle_powers_w = [p for p in cpu_powers_w if p <= idle_threshold_w]
        if not idle_powers_w:
            return None, None

        idle_power_w = statistics.median(idle_powers_w)

        dynamic_uj = 0.0
        for s in samples:
            if s.get("cpu_mw") is None or s.get("dt_s", 0) <= 0:
                continue
            power_w = s["cpu_mw"] / 1000.0
            residual_w = max(power_w - idle_power_w, 0.0)
            dynamic_uj += residual_w * s["dt_s"] * 1_000_000

        return int(dynamic_uj), idle_power_w

    def _resolve_gpu_total_uj(self, gpu_end_uj):
        # type: (Optional[int]) -> Optional[int]
        """
        Total GPU energy in microjoules for this run.
        MSR PP1 snapshot delta first (Tiger Lake). Falls back to summing
        GPUCollector's real per-sample deltas (self.last_gpu_samples,
        populated at line 878 by self.gpu_collector.stop()) when the MSR
        path has nothing, which is every run on GN100 since SPBMEnergyReader
        never overrides read_gpu_msr(). Source agnostic by design, works
        the same way for DCGM, NVML, or any future GPUCollector backend.
        Never returns 0 for a genuinely unmeasured run, only a real sum
        or None, per MIC-3.
        """
        window = self._task_window_ns()
        bounds = getattr(self, "_bounds", {})
        if window:   # PP1 counter read at the t0 and t1 marks
            msr_total = self._compute_gpu_total(bounds["t0"].get("gpu_uj"), bounds["t1"].get("gpu_uj"))
        else:
            msr_total = self._compute_gpu_total(self.start_readings.get("gpu_uj"), gpu_end_uj)
        if msr_total is not None:
            return msr_total
        if not self.last_gpu_samples:
            return None
        if window:   # sampled GPU energy clipped to the workload
            return self._gpu_samples_in_window(*window)
        measured = [
            s.energy_uj for s in self.last_gpu_samples
            if s.energy_uj is not None
        ]
        return sum(measured) if measured else None
    
    def _task_window_ns(self):
        """(t0, t1) in wall ns when both were marked, else None (legacy callers)."""
        bounds = getattr(self, "_bounds", {})
        t0, t1 = bounds.get("t0", {}).get("wall_ns"), bounds.get("t1", {}).get("wall_ns")
        return (t0, t1) if t0 is not None and t1 is not None else None

    def _snapshot_at(self, reader_name, mark):
        """Values a snapshot reader returned at one mark, or None."""
        obs = getattr(self, "_bounds", {}).get(mark, {}).get("snapshots", {}).get(reader_name, {})
        return obs.get("values")

    def _gpu_samples_in_window(self, start_ns, end_ns):
        """GPU sample energy inside [start_ns, end_ns); edge samples split by overlap."""
        from alems_sdk.window import SeriesSample, interval_count
        series = [SeriesSample(s.sample_start_ns, s.sample_end_ns, {"e": s.energy_uj})
                  for s in self.last_gpu_samples]
        value = interval_count(series, "e", start_ns, end_ns).value
        return int(value) if value is not None else None

    def _cstate_counter_pair(self):
        """C-state counters at t0 and t1 when marked, else the legacy start and end snapshots."""
        start, end = self._snapshot_at("msr", "t0"), self._snapshot_at("msr", "t1")
        if self._task_window_ns() and start and end:
            keys = ("c2", "c3", "c6", "c7")
            return ({k: start[k] for k in keys if start.get(k) is not None},
                    {k: end[k] for k in keys if end.get(k) is not None})
        return (self.msr._cstate_start.get("counters", {}),
                self.msr._cstate_end.get("counters", {}))

    def _thermal_state_pair(self, msr_thermal_end):
        """MSR thermal state at t0 and t1 when marked, else the legacy start and end snapshots."""
        start, end = self._snapshot_at("msr", "t0"), self._snapshot_at("msr", "t1")
        if self._task_window_ns() and start and end:
            return start.get("thermal_state"), end.get("thermal_state")
        return self.start_readings.get("msr_thermal"), msr_thermal_end

    def _scheduler_values(self, scheduler_end):
        """
        Scheduler metrics for the run.

        With t0 and t1 marked and the scheduler declaring its metrics: cumulative
        metrics are task deltas, point metrics the value at t1. Otherwise the
        legacy start to end delta.
        """
        if "t1" in getattr(self, "_bounds", {}) and getattr(self.scheduler, "METRICS", None):
            values = {}
            for metric, w in self.window_values("scheduler").items():
                values[metric] = w["task"].value if "task" in w else w["at_t1"]
            values["swap"] = scheduler_end.get("swap")
            return values
        legacy = {}
        start_sched = self.start_readings.get("scheduler", {})
        for key in scheduler_end:
            both_numeric = (key in start_sched
                            and isinstance(scheduler_end[key], (int, float))
                            and isinstance(start_sched[key], (int, float)))
            legacy[key] = scheduler_end[key] - start_sched[key] if both_numeric else scheduler_end[key]
        return legacy

    def stop_measurement(self) -> RawEnergyMeasurement:
        """
        Stop measurement and return raw results.

        This method:
        1. Stops continuous readers and collects their data
        2. Captures snapshot end values
        3. Computes deltas
        4. Assembles RawEnergyMeasurement
        """
        if self.measurement_id is None:
            raise RuntimeError("No measurement in progress")

        # ====================================================================
        # STEP 1: Stop continuous readers FIRST
        # ====================================================================
        # EnergyCollector stop — flushes all adapters (16B3)
        # NormalizedWriter and LegacyWriter flush() called inside stop()
        if self._energy_collector is not None:
            self._energy_collector.stop()
            # Collect buffered v2 samples — inserted after insert_run() in experiment_runner
            self.last_v2_samples = list(self._energy_collector._flushed_v2_samples)
            self.last_legacy_samples = list(self._energy_collector._flushed_legacy_samples)
            # B13: per run sampler stats (rates, ticks, gaps, errors) for sampler_stats / invariant S2
            stats = dict(getattr(self._energy_collector, "_stats", {}) or {})
            rdr = getattr(self._energy_collector, "_reader", None)
            if rdr is not None and hasattr(rdr, "_parse_errors"):
                stats["parse_errors"] = rdr._parse_errors
                rdr._parse_errors = 0      # per run count, not since process start
            self.last_sampler_stats = [stats] if stats else []
            self._energy_collector = None
        else:
            self.last_sampler_stats = []
        # SPEC_03A: NIC collector stop
        self.last_nic_samples = []
        if self._nic_collector is not None:
            self._nic_collector.stop()
            self.last_nic_samples = list(self._nic_collector._flushed_nic_samples)
            self._nic_collector = None
        samples = []   # legacy var kept — downstream code checks len(samples)

        interrupt_samples = []
        if (
            hasattr(self, "collect_interrupt_samples")
            and self.collect_interrupt_samples
        ):
            interrupt_samples = self.scheduler.stop_interrupt_sampling()
            logger.debug(f"Collected {len(interrupt_samples)} interrupt samples")
            io_samples        = list(self._io_samples)
            self._io_samples  = []


        # ====================================================================
        # Store samples in instance for later access by harness
        # ====================================================================
        self.last_interrupt_samples = interrupt_samples
        self.last_io_samples        = io_samples if 'io_samples' in locals() else []
        self.last_samples = samples
        # Stop GPU collector and store samples for harness access
        # Returns empty list if NoneBackend or no samples collected
        self.last_gpu_samples = self.gpu_collector.stop()
        # B9: coverage facts of this run, persisted by run_persistence (EEI-1)
        self.last_dcgm_coverage = dict(getattr(self.gpu_collector, "last_coverage", {}) or {})
        # Traffic results of this window (one dict per reader), persisted by run_persistence
        self.last_traffic = self.traffic_collector.stop()
        (self.last_gpu_dynamic_local_uj,
         self.last_gpu_idle_power_w_local) = self._resolve_gpu_dynamic_local_uj(
            self.last_gpu_samples
        )
        (self.last_cpu_dynamic_local_uj,
         self.last_cpu_idle_power_w_local) = self._resolve_cpu_dynamic_local_uj()
        # SPBMSampler retired (16B3) — EnergyCollector handles GN100 now
        self.last_spbm_samples = []
 
        # SPEC_SPBM_FULL_TELEMETRY: compute coverage from flushed v2 samples.
        # Count ticks where domain 25 (SOC_PKG) was actually measured as
        # proxy for all 6 new power telemetry channels (they're read together
        # in the same tick). Expected = run_duration * sampling_rate.
        # Stored on self for harness.py ml_features carry-through.
        self.spbm_telemetry_coverage = None
        try:
            from core.readers.energy_sample_v2 import SOURCE_SPBM
            spbm_v2 = [
                s for s in self.last_v2_samples
                if getattr(s, 'source_id', None) == SOURCE_SPBM
            ]
            if spbm_v2:
                # domain_id 25 = SOC_PKG (SPEC_SPBM_FULL_TELEMETRY, migration v76)
                window = self._task_window_ns()
                if window:   # samples and expected count over [t0, t1)
                    spbm_v2 = [s for s in spbm_v2
                               if window[0] <= (getattr(s, "timestamp_ns", None) or -1) < window[1]]
                    run_dur_s = (window[1] - window[0]) / 1e9
                else:
                    run_dur_s = (time.time() - self.start_time)
                observed = sum(1 for s in spbm_v2 if 25 in s.domains)
                try:                                   # 46.33: the SPBM reader's own rate, not the engine's
                    from core.readers.spbm_energy_reader import SPBM_SAMPLING_HZ as _spbm_hz0
                    from core.readers.sampling_policy import effective_hz as _eff_hz
                    spbm_hz = float(_eff_hz("SPBM", _spbm_hz0))
                except Exception:
                    from core.readers.spbm_energy_reader import SPBM_SAMPLING_HZ as _spbm_hz
                    spbm_hz = float(_spbm_hz)
                expected = int(run_dur_s * spbm_hz)
                coverage_pct = round(observed / expected * 100, 2) if expected > 0 else None
                self.spbm_telemetry_coverage = {
                    "spbm_power_sampling_freq_hz": spbm_hz,             # 46.33
                    "spbm_samples_expected":        expected,
                    "spbm_samples_observed":        observed,
                    "spbm_sample_coverage_pct":     coverage_pct,
                    "spbm_integration_method":      "rectangular",
                }
        except Exception as e:
            logger.warning("stop_measurement: spbm coverage computation failed: %s", e)
            self.spbm_telemetry_coverage = None
        self.last_rail_result = (
            self.power_rail_sampler.stop() if self.power_rail_sampler else None
        )        
        logger.debug("stop_measurement: %d gpu_samples collected",
                     len(self.last_gpu_samples))
        # Optional: separate by type if samples have type field
        # Optional: separate by type if samples have type field
        self.last_energy_samples = []       
        self.last_cpu_samples = []

        # Try to categorize samples if they have a 'type' field
        # If we need to categorize, we need to know the tuple structure
        # For example, if samples are (timestamp, type, value) tuples
        for sample in samples:
            # Chunk 2: samples are now dicts (not tuples)
            if isinstance(sample, dict):
                self.last_energy_samples.append(sample)
            elif isinstance(sample, (tuple, list)) and len(sample) >= 2:
                # backward compat — old tuple format (timestamp, energy_dict)
                self.last_energy_samples.append(sample)
                # Add more logic based on actual formatif hasattr(self.energy_engine, 'samples'):
        # Stop side-sampler — no more IO/interrupt samples after this point
        self._side_sampling_active = False
        if hasattr(self, "_side_sampling_thread") and self._side_sampling_thread:
            self._side_sampling_thread.join(timeout=2.0)
        # Stop perf and get accumulated counters

        window = self._task_window_ns()
        if window and hasattr(self.perf, "set_window"):
            self.perf.set_window(*window)          # interval counts clipped to [t0, t1)
        perf_data = self.perf.stop_process_measurement() if self._platform_caps.has_perf else {}
        if window and hasattr(self.perf, "window_counters"):
            # snapshot counters (macOS kperf): task deltas from the t0 and t1 marks
            perf_data = self.perf.window_counters(self.window_values("cpu_reader")) or perf_data
 
        # Stop turbostat and get continuous data
        _has_freq_reader = (
            self._platform_caps.has_turbostat or
            (self._platform_caps.arch == "aarch64" and self._platform_caps.has_arm_pmu) or
            self.turbostat.is_available()  # IOReportCPUFreqReader on Darwin
        )
        if self._task_window_ns() and hasattr(self.turbostat, "set_window"):
            self.turbostat.set_window(*self._task_window_ns())   # mean frequency over [t0, t1)
        turbostat_data = self.turbostat.stop_monitoring() if _has_freq_reader else {"dataframe": None, "num_samples": 0, "duration_seconds": 0.0, "summary": {}}
        thermal_samples = self._stop_thermal_sampling()
        # ====================================================================
        # STEP 2: Capture snapshot readers END values
        # ====================================================================
        rapl_end = self.rapl.read_energy()
        energy_end = self.rapl.read_normalized()
        # tm1: the energy window closes after the end read.
        self.tm1_ns, self.tm1_mono_ns = time.time_ns(), time.monotonic_ns()
        # GPU PP1 end counter — paired with start captured in start_measurement()
        gpu_end_uj  = ReaderFactory.get_gpu_energy_uj(self.rapl)
        scheduler_end = self.scheduler.read_all()

        # ====================================================================
        # STEP 3: Capture MSR thermal snapshot at END (BEFORE timestamp)
        # ====================================================================
        msr_thermal_end = None
        msr_available = (
            hasattr(self.msr, "helper_available") and self.msr.helper_available
        ) or self.msr.rdmsr_available
        if hasattr(self, "msr") and msr_available:
            try:
                msr_thermal_end = self.msr.snapshot_thermal_state()
                if msr_thermal_end is not None:
                    logger.info(
                        "msr thermal end package %s core %s",
                        msr_thermal_end["package"], msr_thermal_end["core"],
                    )
                    logger.debug("msr thermal end: %s", msr_thermal_end)
            except Exception as e:
                logger.warning("could not capture end msr thermal: %s", e)



        # Set end time IMMEDIATELY after thermal snapshot
        self.end_time = time.time()
        duration_seconds = self.end_time - self.start_time

        # Capture sensor temps AFTER timestamp (less timing-critical)
        sensor_end = self.sensor.read_temperatures()

        # ====================================================================
        # STEP 3: Compute deltas for snapshot readers
        # ====================================================================
        start_rapl = self.start_readings.get("rapl", {})

        # Scheduler delta
        scheduler_delta = self._scheduler_values(scheduler_end)
        logger.debug("scheduler_delta keys: %s", list(scheduler_delta.keys()))
        logger.info("run queue %s", scheduler_delta.get("runnable", "not found"))

        # ====================================================================
        # STEP 4: Calculate actual sampling rate
        # ====================================================================
        actual_sampling_rate = (
            len(samples) / duration_seconds if duration_seconds > 0 else 0
        )

        # ====================================================================
        # STEP 5: Validate perf data
        # ====================================================================
        if hasattr(perf_data, "duration_seconds") and perf_data.duration_seconds <= 0:
            logger.warning(f"perf duration invalid: {perf_data.duration_seconds}s")

        # ====================================================================
        # Capture MSR metrics and calculate C-state deltas
        # ====================================================================
        msr_metrics = {}
        msr_available = (
            hasattr(self.msr, "helper_available") and self.msr.helper_available
        ) or self.msr.rdmsr_available

        if hasattr(self, "msr") and msr_available:
            try:
                # Get base MSR metrics (ring bus, thermal, etc.)
                msr_metrics = self.msr.get_all_metrics()

                # ========== NEW: Calculate C-state deltas if start exists ==========
                if hasattr(self.msr, "_cstate_start") and self.msr._cstate_start:
                    # Capture end snapshot
                    self.msr._cstate_end = self.msr.snapshot_cstate_counters()

                    start_counters, end_counters = self._cstate_counter_pair()

                    cstate_deltas = {}
                    for state in ["c2", "c3", "c6", "c7"]:
                        start_val = start_counters.get(state, 0)
                        end_val = end_counters.get(state, 0)
                        delta_raw = max(0, end_val - start_val)

                        # Convert to seconds using TSC frequency
                        if (
                            hasattr(self.msr, "tsc_frequency_hz")
                            and self.msr.tsc_frequency_hz
                        ):
                            delta_sec = delta_raw / self.msr.tsc_frequency_hz
                        else:
                            delta_sec = delta_raw / 2.8e9  # Fallback

                        # Add directly to msr_metrics top level (for DB)
                        msr_metrics[f"{state}_time_seconds"] = delta_sec
                        cstate_deltas[f"{state}_delta_raw"] = delta_raw

                    msr_metrics["cstate_deltas"] = cstate_deltas
                    logger.debug(
                        f"C-state deltas (sec): c2={msr_metrics.get('c2_time_seconds', 0):.3f}"
                    )

                # Debug prints
                logger.debug("msr_metrics object id: %s", id(msr_metrics))
                logger.info("msr c2 time %.3f s", msr_metrics.get("c2_time_seconds", 0))
                logger.debug("msr_metrics keys: %s", list(msr_metrics.keys()))

            except Exception as e:
                logger.warning(f"MSR measurement failed: {e}")

        # Set end time and duration AFTER all readings are done
        self.end_time = time.time()
        duration_seconds = self.end_time - self.start_time

        # ====================================================================
        # STEP 7: Calculate derived thermal metrics (BEFORE building measurement)
        # ====================================================================
        thermal_start, thermal_end = self._thermal_state_pair(msr_thermal_end)

        thermal_during_experiment = 0
        thermal_now_active = 0
        thermal_since_boot = 0

        if thermal_start and thermal_end:
            # Get package and core log bits
            start_pkg_log = thermal_start["package"].get("thermal_log", 0)
            start_core_log = thermal_start["core"].get("thermal_log", 0)
            end_pkg_log = thermal_end["package"].get("thermal_log", 0)
            end_core_log = thermal_end["core"].get("thermal_log", 0)

            # Get current throttling state at end
            end_pkg_now = thermal_end["package"].get("thermal_now", 0)
            end_core_now = thermal_end["core"].get("thermal_now", 0)

            # Combined OR logic
            start_combined_log = 1 if (start_pkg_log == 1 or start_core_log == 1) else 0
            end_combined_log = 1 if (end_pkg_log == 1 or end_core_log == 1) else 0

            # Did throttling occur DURING experiment?
            thermal_during_experiment = (
                1 if end_combined_log > start_combined_log else 0
            )

            # Is system throttling NOW at end?
            thermal_now_active = 1 if (end_pkg_now == 1 or end_core_now == 1) else 0

            # Has system ever throttled since boot?
            thermal_since_boot = end_combined_log

        # Print derived metrics for verification (temporary)
        logger.info(
            "thermal derived during_experiment %s now_active %s since_boot %s",
            thermal_during_experiment, thermal_now_active, thermal_since_boot,
        )

        # ====================================================================
        # STEP 8: Build raw measurement object
        # ====================================================================
        # Workload window [t0, t1] when both were marked, else the engine's own reads (tm0, tm1).
        bounds = getattr(self, "_bounds", {})
        if "t0" in bounds and "t1" in bounds:
            start_rapl, rapl_end = bounds["t0"]["read"], bounds["t1"]["read"]
            window_s = (bounds["t1"]["perf_ns"] - bounds["t0"]["perf_ns"]) / 1e9
        else:
            window_s = (self.tm1_mono_ns - self.tm0_mono_ns) / 1e9
        measurement = RawEnergyMeasurement(
            measurement_id=self.measurement_id,
            start_time=self.start_time,
            end_time=self.end_time,
            # Baseline energy = idle power × this duration, the same window as the energy.
            duration_seconds=window_s,
            # RAPL (snapshot)
            rapl_start_uj=start_rapl,
            rapl_end_uj=rapl_end,
            # Window marked: package and core energy must come from the same t0 and t1 reads as
            # pre and post (conservation), so the engine's own normalized reads are not passed.
            energy_start=None if "t0" in bounds and "t1" in bounds else self.start_readings.get("energy_start"),
            energy_end=None if "t0" in bounds and "t1" in bounds else energy_end,
            # perf (continuous) - store object directly
            perf=perf_data,
            # turbostat (continuous) - store the full data dictionary
            turbostat=turbostat_data,
            # thermal (sensor)
            thermal=(
                sensor_end.to_dict() if hasattr(sensor_end, "to_dict") else sensor_end
            ),
            thermal_samples=thermal_samples,
            # Swap Start and end fileds
            scheduler_start=self.scheduler_start,
            scheduler_end=scheduler_end,
            # scheduler (snapshot with delta)
            scheduler_metrics=scheduler_delta,
            # High-frequency samples
            samples=samples,
            io_samples=self.last_io_samples,
            # Actual sampling rate
            sampling_rate_hz=actual_sampling_rate,
            # MSR metrics
            msr_metrics=msr_metrics,
            # NEW: Pass derived thermal values
            thermal_during_experiment=thermal_during_experiment,
            thermal_now_active=thermal_now_active,
            thermal_since_boot=thermal_since_boot,
            # GPU total energy for this run. MSR PP1 on Tiger Lake, falls
            # back to summed GPUCollector samples (DCGM on GN100) otherwise.
            gpu_total_uj=self._resolve_gpu_total_uj(gpu_end_uj),
            gpu_dynamic_local_uj=self.last_gpu_dynamic_local_uj,
            gpu_idle_power_w_local=self.last_gpu_idle_power_w_local,
            cpu_dynamic_local_uj=self.last_cpu_dynamic_local_uj,
            cpu_idle_power_w_local=self.last_cpu_idle_power_w_local,
            # True unless this reader is genuinely Intel RAPL. The
            # package=core+uncore+dram decomposition is an Intel-specific
            # physical model, not a universal one, same class of bug as
            # the GPU one fixed earlier tonight, fixed here for uncore.
            uncore_unavailable=(
                self.rapl is None or self.rapl.get_name() != "RAPLReader"
            ),
            # Metadata with thermal calculations
            # Metadata with thermal calculations
            metadata={
                "hostname": platform.node(),
                "python_version": sys.version.split()[0],
                "cpu_affinity": (
                    list(os.sched_getaffinity(0))
                    if hasattr(os, "sched_getaffinity")
                    else []
                ),
                "pinned_cores": self.pinned_cores,
                "turbostat_version": self.turbostat.turbostat_version if self._platform_caps.has_turbostat else None,
                "cpu_topology": self.turbostat.cpu_topology if self._platform_caps.has_turbostat else {},
                # Raw thermal snapshots
                "thermal_start": thermal_start,
                "thermal_end": thermal_end,
                # Derived thermal metrics
                "thermal_during_experiment": thermal_during_experiment,
                "thermal_now_active": thermal_now_active,
                "thermal_since_boot": thermal_since_boot,
            },
        )

        # Add baseline info if available
        if self.idle_baseline:
            measurement.metadata["baseline_available"] = True
            measurement.metadata["baseline_power_watts"] = self.idle_baseline

        self.measurement = measurement
        self.measurement_id = None
        self.print_summary(measurement)
        return measurement

    def print_summary(self, measurement: RawEnergyMeasurement):
        """
        Print a comprehensive summary of all collected data.
        """
        # Called from stop_measurement inside the gate: no output I/O; records
        # buffer and format after t1. No work at all when INFO is off.
        if not logger.isEnabledFor(logging.INFO):
            return
        logger.info("energy engine summary")

        # 1. Timing
        logger.info(
            "duration %.3f s (start %.3f, end %.3f)",
            measurement.duration_seconds, measurement.start_time, measurement.end_time,
        )

        # 2. RAPL Energy (snapshot deltas)
        rapl_start = measurement.rapl_start_uj
        rapl_end = measurement.rapl_end_uj
        # one line per RAPL domain follows (snapshot deltas)
        for domain in set(rapl_start.keys()) | set(rapl_end.keys()):
            start_val = rapl_start.get(domain, 0)
            end_val = rapl_end.get(domain, 0)
            delta = end_val - start_val
            logger.info("rapl %s %d uJ (%.6f J)", domain, delta, delta / 1e6)

        # 3. perf counters – using correct attribute names
        if measurement.perf:
            perf = measurement.perf
            # perf counters follow, one line each
            # Instructions
            if hasattr(perf, "instructions_retired"):
                logger.info("perf instructions %d", perf.instructions_retired)
            # Cycles
            if hasattr(perf, "cpu_cycles"):
                logger.info("perf cycles %d", perf.cpu_cycles)
            # IPC (method)
            if hasattr(perf, "instructions_per_cycle"):
                logger.info("perf ipc %.2f", perf.instructions_per_cycle())
            # Cache
            if hasattr(perf, "cache_references"):
                logger.info("perf cache references %d", perf.cache_references)
            if hasattr(perf, "cache_misses"):
                logger.info("perf cache misses %d", perf.cache_misses)
                if perf.cache_references:
                    miss_rate = perf.cache_misses / perf.cache_references
                    logger.info("perf cache miss rate %.2f%%", miss_rate * 100)
            # Page faults
            major = getattr(perf, "major_page_faults", 0)
            minor = getattr(perf, "minor_page_faults", 0)
            if major or minor:
                logger.info("perf page faults %d (major %d, minor %d)", major + minor, major, minor)
            # Context switches
            vol = getattr(perf, "context_switches_voluntary", 0)
            invol = getattr(perf, "context_switches_involuntary", 0)
            if vol or invol:
                logger.info("perf context switches voluntary %d involuntary %d", vol, invol)
            # Thread migrations
            if hasattr(perf, "thread_migrations"):
                logger.info("perf thread migrations %d", perf.thread_migrations)

        # 4. Turbostat continuous data
        if measurement.turbostat and measurement.turbostat.get("dataframe") is not None:
            df = measurement.turbostat["dataframe"]
            summary = measurement.turbostat.get("summary", {})
            logger.info(
                "turbostat summary over %.2f s, %s samples",
                measurement.turbostat.get("duration_seconds", 0),
                measurement.turbostat.get("num_samples", 0),
            )
            # C‑states
            cstates = [k for k in summary if k.endswith("_mean") and k.startswith("C")]
            if cstates:
                for c in sorted(cstates):
                    logger.info("turbostat residency %s %.2f%%", c, summary[c])
            # Frequency
            if "frequency_mean" in summary:
                logger.info(
                    "turbostat frequency MHz mean %.0f min %.0f max %.0f std %.2f",
                    summary["frequency_mean"], summary.get("frequency_min", 0),
                    summary.get("frequency_max", 0), summary.get("frequency_stddev", 0),
                )
            # Temperature
            if "package_temp_mean" in summary:
                logger.info("turbostat package temp mean %.1f C", summary["package_temp_mean"])
            # First turbostat rows are a dump: debug only, and only built when enabled.
            if len(df) > 0 and logger.isEnabledFor(logging.DEBUG):
                for i in range(min(3, len(df))):
                    logger.debug("turbostat sample %d: %s", i + 1, df.iloc[i].to_dict())

        # 5. MSR metrics
        if measurement.msr_metrics:
            msr = measurement.msr_metrics
            # msr metrics follow, one line each
            ring_bus = msr.get("ring_bus", {})
            if ring_bus:
                logger.info("msr ring bus frequency %.1f MHz", ring_bus.get("current_mhz", 0))
            if "wakeup_latency_us" in msr:
                logger.info("msr wake up latency %.2f us", msr["wakeup_latency_us"])
            if "thermal_throttle" in msr:
                logger.info("msr thermal throttle flag %s", msr["thermal_throttle"])

        # 6. Scheduler metrics
        if measurement.scheduler_metrics:
            sched = measurement.scheduler_metrics
            logger.info(
                "scheduler switches voluntary %s involuntary %s, migrations %s",
                sched.get("voluntary_switches", 0), sched.get("involuntary_switches", 0),
                sched.get("thread_migrations", 0),
            )
            logger.info(
                "scheduler run queue %.2f, kernel %.2f ms, user %.2f ms",
                sched.get("runnable", 0), sched.get("system_time", 0), sched.get("user_time", 0),
            )

        # 7. High‑frequency samples
        if measurement.samples:
            logger.info("high frequency samples in measurement: %d", len(measurement.samples))
            if len(measurement.samples) > 0:
                logger.debug("first sample: %s", measurement.samples[0])

    # ------------------------------------------------------------------------
    # Context manager interface
    # ------------------------------------------------------------------------
    def __enter__(self):
        """Enter context: start measurement."""
        self.start_measurement()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Exit context: stop measurement and store result in self.measurement."""
        self.measurement = self.stop_measurement()

    # ------------------------------------------------------------------------
    # Multiple‑run convenience
    # ------------------------------------------------------------------------
    def run_multiple(
        self,
        func: Callable,
        args: tuple = (),
        kwargs: dict = None,
        iterations: int = 10,
        cool_down: Optional[int] = None,
        output_file: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Run a function multiple times, measuring each run and collecting statistics.

        Args:
            func: The function to run (should contain the AI workload).
            args: Positional arguments for the function.
            kwargs: Keyword arguments for the function.
            iterations: Number of runs.
            cool_down: Seconds to wait between runs (default from config).
            output_file: Optional JSON file to save results.

        Returns:
            A dictionary containing:
                - 'all_runs': list of RawEnergyMeasurement objects
                - 'summary': statistical summary of key metrics
                - 'metadata': run parameters

        Req 3.4: Automated 10‑run iteration.
        """
        if kwargs is None:
            kwargs = {}
        if cool_down is None:
            cool_down = self.cool_down_seconds

        progress.info("iterations %d  cool down %s s", iterations, cool_down)

        results = []
        for i in range(iterations):
            progress.info("iteration %d/%d", i + 1, iterations)
            with self as engine:
                result = func(*args, **kwargs)
            results.append(self.measurement)

            if i < iterations - 1:
                time.sleep(cool_down)

        # Compute summary statistics
        summaries = {}
        metrics = [
            ("package_energy_uj", "µJ"),
            ("core_energy_uj", "µJ"),
            ("duration_seconds", "s"),
        ]

        for metric, unit in metrics:
            values = []
            for m in results:
                if m is not None:
                    if metric == "package_energy_uj":
                        values.append(m.package_energy_uj)
                    elif metric == "core_energy_uj":
                        values.append(m.core_energy_uj)
                    elif metric == "duration_seconds":
                        values.append(m.duration_seconds)

            if values:
                summaries[metric] = {
                    "mean": statistics.mean(values),
                    "median": statistics.median(values),
                    "stdev": statistics.stdev(values) if len(values) > 1 else 0,
                    "min": min(values),
                    "max": max(values),
                    "unit": unit,
                }

        output = {
            "metadata": {
                "iterations": iterations,
                "cool_down_seconds": cool_down,
                "function": func.__name__,
                "baseline_available": self.idle_baseline is not None,
            },
            "all_runs": [m.to_dict() if m else {} for m in results if m is not None],
            "summary": summaries,
        }

        if output_file:
            with open(output_file, "w") as f:
                json.dump(output, f, indent=2, default=str)
            progress.info("results saved  %s", output_file)

        return output

    def __str__(self) -> str:
        """String representation of the energy engine."""
        readers = []
        if self.rapl:
            readers.append("rapl")
        if self.perf.perf_available:
            readers.append("perf")
        if self._platform_caps.has_turbostat:
            readers.append("turbostat")
        if self.sensor.available_sensors:
            readers.append("sensor")
        if self.msr.rdmsr_available:
            readers.append("msr")

        return f"EnergyEngine(readers={', '.join(readers)})"


# ============================================================================
# Example usage (standalone test)
# ============================================================================
if __name__ == "__main__":
    import json

    from core.config_loader import ConfigLoader

    # Set up logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    from core.observability.console import get_console
    con = get_console()
    con.section("energy engine test, raw measurements only")

    # Load configuration from Module 0
    config_loader = ConfigLoader()
    config = config_loader.get_hardware_config()  # hw_config.json

    # Merge with app settings
    settings = config_loader.get_settings()

    # Handle settings (could be dict or object from config_loader)
    if hasattr(settings, "__dict__"):
        config["settings"] = settings.__dict__
    else:
        config["settings"] = settings

    # Create engine
    engine = EnergyEngine(config)
    con.line(str(engine))

    # Measure idle baseline (optional – stored as metadata)
    con.line("measuring idle baseline (2 samples of 2 s each)")
    baseline = engine.measure_idle_baseline(
        duration_seconds=2, num_samples=2, pre_wait_seconds=2
    )
    con.kv("idle baseline", "%s W (metadata only, not applied to raw data)" % baseline)

    # Simple workload for testing
    def dummy_workload():
        """A dummy workload that just sleeps."""
        time.sleep(1)
        return "done"

    # Single measurement – returns RAW data only
    con.line("running single measurement (raw data)")
    with engine as m:
        result = dummy_workload()

    con.kv("result", result)
    con.kv("raw package energy", "%.4f J" % (engine.measurement.package_energy_uj / 1e6))
    con.kv("raw core energy", "%.4f J" % (engine.measurement.core_energy_uj / 1e6))

    if engine.measurement.metadata.get("baseline_available"):
        con.kv("baseline available", "%s W (EnergyAnalyzer computes corrected values)" % engine.measurement.metadata["baseline_power_watts"])

    # Multiple runs
    con.line("running 3 iterations with 2 s cool down")
    stats = engine.run_multiple(dummy_workload, iterations=3, cool_down=2)

    con.section("summary statistics (raw values)")
    for metric, values in stats["summary"].items():
        con.kv(metric, "mean %.2f %s, stdev %.2f" % (values["mean"], values["unit"], values["stdev"]))

    con.line("test complete: raw measurements only, baseline stored separately")
