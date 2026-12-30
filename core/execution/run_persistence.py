"""
run_persistence.py — Single owner of run insertion, sample storage, and ETL chain.

Extracted from ExperimentRunner so both ExperimentRunner (normal path) and
GoalExecutionManager (retry path) share identical run persistence logic.
Neither path duplicates — both delegate here.

Design:
    RunPersistenceService.insert_one_run()
        → _insert_run_row()       insert run + provenance + validate + normalization_factors stub
        → _insert_samples()       all sample tables
        → _insert_events()        orchestration events + LLM interactions
        → _run_post_etl()         full ETL chain (sync)
        → _apply_duration_fix()   fix_run / fix_run_with_pretask

Energy units: all µJ (REAL). NULL = not yet computed, 0 = computed and is zero.
All operations are synchronous — no async, no threads.
"""

import logging
from typing import Optional

from core.utils.provenance import record_run_provenance
from core.attribution.legacy_v1.phase_attribution_etl import compute_phase_attribution
from core.attribution.legacy_v1.aggregate_hardware_metrics import aggregate_hardware_metrics
from core.attribution.legacy_v1.energy_attribution_etl import compute_energy_attribution, populate_tool_failure_wasted_energy
from core.attribution.legacy_v1.duration_fix_etl import fix_run, fix_run_with_pretask
from core.attribution.legacy_v1.ttft_tpot_etl import populate_run as populate_ttft_tpot
from core.attribution.conservation_residual import compute_conservation_residual
from contextlib import nullcontext


def refresh_task_energy(run_id, conn):
    """Step 4c (standard task_energy_v1): the run's wall energy, then its attempts and goals
    take this run's final values: attributed (laws G1, G3) and task energy (laws G5 to G7)."""
    # Imported on use, like step 4b, so this module loads without the attribution modules
    from core.attribution import task_energy
    from core.attribution.legacy_v1 import goal_execution_etl
    task_energy.compute_wall(run_id, conn)
    task_energy.count_llm_calls(run_id, conn)   # one source: the recorded interactions, failed and retried included
    goal_ids = conn.execute("SELECT DISTINCT goal_id FROM goal_attempt WHERE run_id = ?", (run_id,)).fetchall()
    # A run belongs to at most a few goals; each goal is refreshed once, attempts first, then task energy
    for (goal_id,) in goal_ids:
        goal_execution_etl.process_one(goal_id, conn)
        task_energy.refresh_goal(goal_id, conn)


def _stage(stages, stage_id):
    """Stage context when a recorder is bound, else a no op (39.5.2c)."""
    if stages is None:
        return nullcontext({"counts": {}, "outcome": None, "reason": None})
    return stages.stage(stage_id)


def _capture(exc, code):
    """C-ERR capture of a swallowed failure; never raises, never alters flow (2d)."""
    try:
        from core.observability import errors as _obs_errors
        _obs_errors.capture(exc, code=code, component=__name__)
    except Exception as _ce:  # noqa: BLE001  capture never breaks persistence (5.2a)
        logger.debug("error capture unavailable: %s", _ce)


def _capture_msg(message, code):
    """C-ERR capture of a failure observed without an exception (2d)."""
    try:
        from core.observability import errors as _obs_errors
        _obs_errors.capture_message(message, code, component=__name__)
    except Exception as _ce:  # noqa: BLE001  capture never breaks persistence (5.2a)
        logger.debug("error capture unavailable: %s", _ce)


def _tx(stages):
    """Transaction scope of the recorder, else a no op (39.5.2c)."""
    return nullcontext() if stages is None else stages.tx_scope()


logger = logging.getLogger(__name__)


def aggregate_run_stats(run_id, cpu_samples, interrupt_samples, thermal_samples=None):
    # type: (int, list, list, Optional[list]) -> dict
    """
    Aggregate hardware stats for one run (single implementation, all paths).

    Moved unchanged from ExperimentRunner.aggregate_run_stats. Temperatures use
    calculate_thermal_metrics, the same function the harness uses for
    start_temp_c, so they can never diverge (TD-1).

    Returns:
        dict for db.update_run_stats().
    """
    from core.execution.sample_processor import calculate_thermal_metrics

    stats = {
        "run_id": run_id,
        # G90: None until measured; 0.0 stored "not measured" as a value (INV-E1).
        "cpu_busy_mhz": None,
        "cpu_avg_mhz": None,
        "package_temp_celsius": None,
        "max_temp_c": None,
        "min_temp_c": None,
        "interrupt_rate": None,
    }
    if cpu_samples:
        busy = [s.get("cpu_busy_mhz", 0) for s in cpu_samples if s.get("cpu_busy_mhz")]
        avg = [s.get("cpu_avg_mhz", 0) for s in cpu_samples if s.get("cpu_avg_mhz")]
        if busy:
            stats["cpu_busy_mhz"] = sum(busy) / len(busy)
        if avg:
            stats["cpu_avg_mhz"] = sum(avg) / len(avg)
    start_c, max_c, min_c, _delta = calculate_thermal_metrics(cpu_samples, thermal_samples)
    if start_c:
        stats["package_temp_celsius"] = start_c
        stats["max_temp_c"] = max_c
        stats["min_temp_c"] = min_c
    if interrupt_samples:
        rates = [s.get("interrupts_per_sec", 0) for s in interrupt_samples
                 if s.get("interrupts_per_sec")]
        if rates:
            stats["interrupt_rate"] = sum(rates) / len(rates)
    return stats


def attributed_energy_or_none(result):
    # type: (Optional[dict]) -> Optional[int]
    """
    Attributed workload energy (E_attr) of one run or attempt.

    The only quantity allowed for goal and attempt energy (INV-E5). Returns the
    harness value, a measured 0 included; None when the result or the value is
    absent. Never substitutes dynamic, workload or 0 (E4, INV-E1).
    """
    if not result:
        return None
    value = (result.get("ml_features") or {}).get("attributed_energy_uj")
    if value is None:
        import logging
        logging.getLogger(__name__).warning(
            "attributed_energy_uj absent: goal and attempt energy stored as NULL")
        return None
    return int(value)


def orchestration_energy_or_none(result):
    # type: (Optional[dict]) -> Optional[int]
    """Orchestration energy as stored today (layer3 orchestration_tax); None when absent."""
    if not result:
        return None
    try:
        value = result["layer3_derived"]["energy_uj"].get("orchestration_tax")
    except (KeyError, TypeError, AttributeError):
        return None
    return None if value is None else int(value)


def derive_run_fields(agg, ml):
    # type: (dict, dict) -> dict
    """
    Derived run columns from ml_features (single implementation, all paths).

    Moved unchanged from save_pair: frequency fallback where turbostat is absent
    (ARM), avg_task_power_watts, energy_sample_coverage_pct (SPBM, then phase,
    then IOKit sample count), framework_overhead_energy_uj, gpu_attribution_method.
    Every value is None or absent when its inputs are unavailable (PAC-4).
    """
    ml = ml or {}
    if not agg.get("cpu_avg_mhz") and ml.get("frequency_mhz"):
        agg["cpu_avg_mhz"] = ml["frequency_mhz"]
        agg["cpu_busy_mhz"] = ml["frequency_mhz"]
    task_dur_s = ml.get("task_duration_sec") or 0
    fw_s = ml.get("framework_overhead_sec") or 0
    attr_uj = ml.get("attributed_energy_uj") or 0
    spbm_cov = (ml.get("spbm_telemetry_coverage") or {}).get("spbm_sample_coverage_pct")
    phase_cov = ml.get("phase_sample_coverage_pct")
    gpu_dynamic = ml.get("gpu_dynamic_energy_uj") or 0
    gpu_spbm = ml.get("gpu_total_energy_uj") or 0
    if attr_uj and task_dur_s:
        agg["avg_task_power_watts"] = round(attr_uj / 1_000_000.0 / task_dur_s, 4)
    # IOKit samples at 200 ms (5 Hz); used only when SPBM and phase are absent.
    iokit_cov = None
    if spbm_cov is None and phase_cov is None:
        dur_ns = ml.get("task_duration_ns") or 0
        count = ml.get("energy_sample_count") or 0
        if dur_ns > 0 and count > 0:
            iokit_cov = min((count * 200_000_000) / dur_ns * 100, 100.0)
    agg["energy_sample_coverage_pct"] = (
        spbm_cov if spbm_cov is not None else
        phase_cov if phase_cov is not None else iokit_cov)
    if agg.get("avg_task_power_watts") and fw_s:
        agg["framework_overhead_energy_uj"] = round(agg["avg_task_power_watts"] * fw_s * 1_000_000)
    is_spbm = ml.get("spbm_telemetry_coverage") is not None
    if is_spbm and gpu_dynamic > 0:
        agg["gpu_attribution_method"] = "dcgm_field156"
    elif is_spbm and gpu_spbm > 0:
        agg["gpu_attribution_method"] = "spbm_package_v1"
    elif ml.get("reader_method_id") == "iokit_power_reader" and gpu_spbm > 0:
        agg["gpu_attribution_method"] = "iokit_powermetrics"
    elif not is_spbm and gpu_spbm > 0:
        agg["gpu_attribution_method"] = "pp1_msr"
    else:
        agg["gpu_attribution_method"] = "none"
    return agg


def finalize_run_stats(db, run_id, result):
    # type: (object, int, dict) -> None
    """
    Aggregate, derive, and store run stats; always runs (IMPROVEMENTS 11.3).

    Falls back to the sample count coverage query when no coverage is known.
    """
    from core.execution.sample_processor import samples_in_window, task_window
    window = task_window(result.get("ml_features"))   # None for runs without marks
    agg = aggregate_run_stats(
        run_id,
        samples_in_window(result.get("cpu_samples", []), window),
        samples_in_window(result.get("interrupt_samples", []), window),
        samples_in_window(result.get("thermal_samples", []), window),
    )
    derive_run_fields(agg, result.get("ml_features"))
    db.update_run_stats(run_id, agg)
    if not agg.get("energy_sample_coverage_pct"):
        db.runs.update_energy_sample_coverage(run_id)


def _get_platform_arch() -> str:
    """
    Read cpu_architecture from config/hw_config.json.

    RunPersistenceService is stateless (no self.config), so this reads
    hw_config.json directly rather than relying on stored state — mirrors
    ExperimentRunner.get_hardware_info()'s metadata.machine field without
    requiring access to a config_loader instance.

    Returns 'aarch64' on GN100, 'x86_64' on x86_64 platforms, '' if unavailable.
    """
    import json
    from pathlib import Path
    hw_config_path = Path("config/hw_config.json")
    if not hw_config_path.exists():
        return ""
    try:
        with open(hw_config_path) as f:
            data = json.load(f)
        return (data.get("metadata", {}).get("machine") or "").lower()
    except Exception:
        return ""


class PersistenceError(RuntimeError):
    """A run could not be persisted. Raised so no path can lose a run silently (G88)."""


class RunPersistenceService:
    """
    Owns the full lifecycle of persisting one harness result to the DB.

    Stateless — safe to instantiate once at module level and reuse.
    All methods take explicit db/conn arguments — no stored state.
    """

    def insert_one_run(
        self,
        db,
        exp_id: int,
        hw_id: int,
        result: dict,
        workflow_type: str,
        rep_num: int,
        after_run_row=None,
        stages=None,
    ) -> Optional[int]:
        """
        Persist one completed harness result with all samples and ETL.

        Single entry point for both normal and retry paths — guarantees
        identical 120-column run correctness regardless of caller.

        Args:
            db:            DB adapter with insert_* and transaction() methods.
            exp_id:        Parent experiment ID.
            hw_id:         Hardware profile ID.
            result:        Full harness result dict.
            workflow_type: 'linear' or 'agentic' — never 'comparison'.
            rep_num:       Repetition number (1-indexed) for run_number field.

        Returns:
            run_id (int) or None on failure.
        """
        if workflow_type not in ("linear", "agentic"):
            raise PersistenceError("invalid workflow_type=%r" % (workflow_type,))

        # Same order as before: raw transaction, then derived steps (G137 split).
        run_id = self.persist_raw(db, exp_id, hw_id, result, workflow_type,
                                  rep_num, after_run_row, stages=stages)
        self.run_derived(db, run_id, result, stages=stages)
        return run_id

    def persist_raw(
        self,
        db,
        exp_id: int,
        hw_id: int,
        result: dict,
        workflow_type: str,
        rep_num: int,
        after_run_row=None,
        stages=None,
    ) -> int:
        """
        Stage 1 (G137): run row, samples and events in one transaction.

        Durable raw data first; nothing here depends on an ETL, so a failing
        derived step can never roll this back.

        Returns:
            run_id of the committed run.
        """
        if workflow_type not in ("linear", "agentic"):
            raise PersistenceError("invalid workflow_type=%r" % (workflow_type,))

        # run_number must be stamped before insert so ETL sees it
        result["ml_features"]["run_number"] = rep_num

        # tx_scope wraps the transaction so a rollback downgrades every stage
        # recorded inside it (their writes did not survive).
        with _tx(stages), db.transaction():
            with _stage(stages, "persist_run") as _s:
                run_id = self._insert_run_row(db, exp_id, hw_id, result, workflow_type)
                if run_id is None:
                    # Visible on every path (G88); the transaction rolls back.
                    raise PersistenceError(
                        "insert_run returned None (exp_id=%s, workflow=%s)" % (exp_id, workflow_type)
                    )
                # Run identity (39.5.2c): same transaction as the run row.
                _uid = result.get("ml_features", {}).get("global_run_id")
                if _uid:
                    db.db.execute("UPDATE runs SET global_run_id = ? WHERE run_id = ?",
                                  (_uid, run_id))
                # Sequencer attempt link: same transaction as the run row. Mandatory
                # when a step attempt is active (failure rolls this run back);
                # ordinary runs outside the sequencer are unchanged.
                from core.sequencer.context import link_run
                link_run(db, run_id, workflow_type, rep_num)
                _s["counts"] = {"runs": 1}
            if after_run_row is not None:
                # Caller hook inside the transaction, right after the run row:
                # span flush and attempt span id backfill (EEI-4).
                with _stage(stages, "spans"):
                    after_run_row(run_id)
            with _stage(stages, "persist_samples"):
                self._insert_samples(db, run_id, result)
                self._insert_events(db, run_id, result)
                self._link_tool_failures(db, run_id)   # B7b
        return run_id

    def run_derived(self, db, run_id: int, result: dict, stages=None) -> None:
        """
        Stage 2 (G137): steps that read committed samples, ETL, duration fix,
        residual. Runs only after persist_raw committed.
        """
        # Steps that commit on their own or read committed samples (G73).
        # NIC samples and hardware telemetry ETLs: first part of etl_hardware.
        with _stage(stages, "etl_hardware"):
            self._insert_after_commit(db, run_id, result)

        # ETL runs outside transaction — each ETL function is idempotent
        self._run_post_etl(db, run_id, stages)
        # Duration fix corrects attributed energy: last part of attribution.
        with _stage(stages, "attribution"):
            self._apply_duration_fix(run_id, result)
        self._insert_task_events(db, run_id)
        with _stage(stages, "residual"):
            self._compute_residual(run_id, db)

    def _insert_task_events(self, db, run_id: int) -> None:
        """
        task_start (t0) and task_end (t1) on the run span, from the run row after the
        duration fix wrote pre_task_duration_ns and task_duration_ns (45.8). Once per
        run span; a missing value means no event (never a guessed time).
        """
        try:
            conn = db.db.conn
            row = conn.execute("SELECT start_time_ns, pre_task_duration_ns, task_duration_ns "
                               "FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            sid = conn.execute("SELECT span_id FROM spans WHERE run_id = ? AND kind = 'run'",
                               (run_id,)).fetchone()
            if not row or not sid or row[0] is None or row[1] is None:
                return
            if conn.execute("SELECT 1 FROM span_events WHERE span_id = ? AND event_type = 'task_start'",
                            (sid[0],)).fetchone():
                return
            t0 = row[0] + row[1]
            events = [("task_start", t0)] + ([("task_end", t0 + row[2])] if row[2] is not None else [])
            for event_type, ts in events:
                conn.execute("INSERT INTO span_events (span_id, event_type, ts_ns, attributes) "
                             "VALUES (?, ?, ?, ?)", (sid[0], event_type, ts, '{"source": "runs"}'))
            conn.commit()
        except Exception as exc:   # observability only: never costs the run
            logger.warning("task events for run %s not stored: %s", run_id, exc)

    # ── Private helpers — each does exactly one thing ─────────────────────────

    def _insert_run_row(
        self,
        db,
        exp_id: int,
        hw_id: int,
        result: dict,
        workflow_type: str,
    ) -> Optional[int]:
        """
        Insert run row, provenance, quality score, and normalization_factors stub.

        normalization_factors stub inserted here so ETL backfill never skips.
        Only run_id, task_category, workload_type known at this point — all
        other columns are NULL and populated by ETL later.

        Returns run_id or None on failure.
        """
        run_id = db.insert_run(exp_id, hw_id, result)
        if run_id is None:
            logger.warning("_insert_run_row: insert_run returned None")
            return None

        # Provenance must be recorded immediately after insert
        record_run_provenance(
            db, run_id, result, reader_mode=result.get("reader_mode")
        )

        # Quality score — written to run_quality table
        self._score_run(db, run_id, hw_id)

        # B13: sampler loss and rates recorded per run and source, never silent (invariant S2)
        self._insert_sampler_stats(db, run_id, result)

        # B9: DCGM coverage record, every path (EPS-1)
        self._insert_dcgm_coverage(db, run_id, result)
        self._insert_boundary_reads(db, run_id, result)

        # Serving instance (listener PID and start time) behind this experiment, every path (EPS-1)
        self._insert_engine_provenance(db, exp_id)

        # KV cache and queue state sampled during the run, every path (EPS-1)
        self._insert_serving_snapshots(db, run_id, result)

        # Machine and serving instance age at run start, every path (EPS-1)
        self._insert_server_age(db, run_id, exp_id)

        # Memory traffic readers of this run, every path (EPS-1)
        self._insert_traffic(db, run_id, result)

        # Stub row so ETL _backfill_normalization_factors never skips this run
        # All metric columns are NULL — ETL populates them after goal tracking
        task_meta = result.get("task_meta", {}) or {}
        task_category = task_meta.get("category", "custom")
        db.db.execute(
            """INSERT OR IGNORE INTO normalization_factors
               (run_id, task_category, workload_type)
               VALUES (?, ?, ?)""",
            (run_id, task_category, workflow_type),
        )

        return run_id

    def _insert_sampler_stats(self, db, run_id: int, result: dict) -> None:
        """B13: one row per sampler per run. result["sampler_stats"] is a list of
        EnergyCollector._stats dicts filled by the energy engine after stop().
        A missing list is itself recorded (source='none') so invariant S2 flags it."""
        # table defined in core/database/schema.py (CREATE_SAMPLER_STATS, migration v122)
        stats = result.get("sampler_stats") or [{"source": "none"}]
        for s in stats:
            db.db.execute(
                """INSERT OR REPLACE INTO sampler_stats
                   (run_id, source, ticks, emitted, empty, errors, max_gap_ns, late_join, parse_errors,
                    requested_hz, probed_hz, schema_max_hz, effective_hz, achieved_hz,
                    rate_limited, policy_version, policy_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_id, s.get("source"), s.get("ticks"), s.get("emitted"), s.get("empty"),
                 s.get("errors"), s.get("max_gap_ns"), int(bool(s.get("late_join"))),
                 s.get("parse_errors"), s.get("requested_hz"), s.get("probed_hz"),
                 s.get("schema_max_hz"), s.get("effective_hz"), s.get("achieved_hz"),
                 s.get("rate_limited"), s.get("policy_version"), s.get("policy_sha256")),
            )

    def _insert_boundary_reads(self, db, run_id: int, result: dict) -> None:
        """
        Every cumulative counter read at the four run boundaries (core table
        run_boundary_reads). Rows come from the reads the harness already carries; a key is a
        counter when it maps to exactly one cumulative domain of this store's catalog.
        A store without the table (not migrated) logs a warning; nothing is written.
        """
        table = "run_boundary_reads"
        conn = db.db.conn
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            (table,)).fetchone():
            logger.warning("boundary reads not stored: %s absent (store not migrated: alems dev migrate)", table)
            return
        catalog = conn.execute(
            "SELECT domain_id, reader_keys FROM energy_domains WHERE is_cumulative = 1").fetchall()
        rows = boundary_read_rows(run_id, result.get("ml_features") or {}, catalog)
        for r in rows:
            db.db.execute(
                "INSERT OR REPLACE INTO run_boundary_reads "
                "(run_id, mark, source, native_key, domain_id, value_uj, mark_wall_ns) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", r)

    def _insert_dcgm_coverage(self, db, run_id: int, result: dict) -> None:
        """
        B9: one coverage row per run with GPU samples, in the energy_validation
        namespace table. Written only when the extension is active (table
        present), like tool_selection_events. NULL coverage keeps its reason.
        """
        cov = result.get("dcgm_coverage") or {}
        table = "energy_validation_dcgm_coverage"
        if not cov.get("source"):
            return   # no GPU backend on this platform
        if not db.db.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            logger.debug("dcgm coverage not stored: %s absent (extension inactive)", table)
            return
        from core.readers.gpu_collector import coverage_for_run
        # Window contract: coverage of the task window [t0, t1]; legacy runs fall back to the run window
        ml = result.get("ml_features") or {}
        win = (ml.get("task_start_ns"), ml.get("task_end_ns"))
        if win[0] is None or win[1] is None:
            win = db.db.conn.execute(
                "SELECT start_time_ns, end_time_ns FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        share, reason = coverage_for_run(cov, *(win or (None, None)))
        db.db.execute(
            """INSERT OR REPLACE INTO energy_validation_dcgm_coverage
               (run_id, source, ready_status, ready_wait_ms, sampler_start_utc_ns,
                first_valid_utc_ns, last_valid_utc_ns, first_valid_mono_ns, last_valid_mono_ns,
                row_count, interior_gaps_gt_300ms, max_gap_ms, shared_window_coverage,
                coverage_null_reason, cap_detected)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, cov.get("source"), cov.get("ready_status"), cov.get("ready_wait_ms"),
             cov.get("sampler_start_utc_ns"), cov.get("first_valid_utc_ns"),
             cov.get("last_valid_utc_ns"), cov.get("first_valid_mono_ns"),
             cov.get("last_valid_mono_ns"), cov.get("row_count"),
             cov.get("interior_gaps_gt_300ms"), cov.get("max_gap_ms"), share, reason,
             int(bool(cov.get("cap_detected")))),
        )

    _SNAPSHOT_COLS = (
        "timestamp_ns", "engine_name", "engine_type", "snapshot_type", "telemetry_scope",
        "kv_capacity_tokens", "kv_occupied_tokens", "kv_occupancy_fraction",
        "kv_hit_rate_aggregate", "kv_num_evictions", "queue_active", "queue_waiting",
        "queue_completed", "queue_rejected", "extra_json")

    _TRAFFIC_RUN_COLS = ("reader", "method_id", "status", "reason", "pravaha_version", "driver",
                         "cuda", "interval_ms", "device", "sample_count", "baseline_json",
                         "quality_json")
    _TRAFFIC_SAMPLE_COLS = ("t_start_ns", "t_end_ns", "interval_ns", "copy_bytes",
                            "kernel_read_miss_bytes", "kernel_write_bytes",
                            "all_read_miss_bytes", "all_write_bytes", "phase",
                            "measurement_scope", "quality_flag")

    # Traffic families with their own tables (spec 46.14, extension e008). A reader's
    # result names its family in table_family; none means GPU memory traffic (e004),
    # so pravaha and every earlier plugin are stored exactly as before.
    _TRAFFIC_OWN_RUN_COLS = ("reader", "method_id", "fidelity", "status", "reason", "source",
                             "interval_ms", "sample_count", "config_json", "quality_json")
    _TRAFFIC_FAMILIES = {
        # family: (runs table, samples table, run columns, sample columns, run fields repeated per sample)
        "gpu_mem_traffic": ("energy_validation_gpu_mem_traffic_runs", "energy_validation_gpu_mem_traffic_samples",
                            _TRAFFIC_RUN_COLS, _TRAFFIC_SAMPLE_COLS, ("pravaha_version",)),
        "cpu_mem_traffic": ("energy_validation_cpu_mem_traffic_runs", "energy_validation_cpu_mem_traffic_samples",
                            _TRAFFIC_OWN_RUN_COLS,
                            ("t_start_ns", "t_end_ns", "interval_ns", "read_bytes", "write_bytes",
                             "counts_json", "measurement_scope", "quality_flag"), ()),
        "link_traffic": ("energy_validation_link_traffic_runs", "energy_validation_link_traffic_samples",
                         _TRAFFIC_OWN_RUN_COLS,
                         ("link", "t_start_ns", "t_end_ns", "interval_ns", "tx_bytes", "rx_bytes",
                          "quality_flag"), ()),
    }
    _TRAFFIC_DEFAULT_FAMILY = "gpu_mem_traffic"

    def _insert_traffic(self, db, run_id: int, result: dict) -> None:
        """
        One runs row per traffic reader and its samples, in the tables of the
        reader's table_family. A family whose tables do not exist (extension
        not applied) is skipped with a log line. Unavailable or failed readers
        keep their reason; the run stays valid.
        """
        for res in result.get("traffic") or []:
            fam = self._TRAFFIC_FAMILIES.get(res.get("table_family") or self._TRAFFIC_DEFAULT_FAMILY)
            if fam is None:   # a plugin newer than this core: logged, never guessed into a table
                logger.warning("traffic reader %s: unknown table_family %r, not stored",
                               res.get("reader"), res.get("table_family"))
                continue
            if not db.db.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                      (fam[0],)).fetchone():
                logger.debug("traffic reader %s: %s absent (extension inactive)", res.get("reader"), fam[0])
                continue
            self._insert_traffic_one(db, run_id, res, fam)

    def _insert_traffic_one(self, db, run_id: int, res: dict, fam=None) -> None:
        """Run record and sample rows of one traffic reader, in its family's tables."""
        runs_t, samp_t, run_cols, samp_cols, carry = fam or self._TRAFFIC_FAMILIES[self._TRAFFIC_DEFAULT_FAMILY]
        cols = ("run_id",) + run_cols
        db.db.execute("INSERT OR REPLACE INTO %s (%s) VALUES (%s)"
                      % (runs_t, ", ".join(cols), ", ".join("?" * len(cols))),
                      tuple([run_id] + [res.get(c) for c in run_cols]))
        scols = ("run_id", "reader") + carry + samp_cols
        sql = "INSERT INTO %s (%s) VALUES (%s)" % (samp_t, ", ".join(scols), ", ".join("?" * len(scols)))
        head = [run_id, res.get("reader")] + [res.get(c) for c in carry]
        for s in res.get("samples") or []:
            db.db.execute(sql, tuple(head + [s.get(c) for c in samp_cols]))

    def _insert_server_age(self, db, run_id: int, exp_id: int) -> None:
        """
        One energy_validation_server_age row per run (ages at run start).
        Written only when the extension table exists; NULL where no source.
        """
        table = "energy_validation_server_age"
        if not db.db.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            logger.debug("server age not stored: %s absent (extension inactive)", table)
            return
        from core.serving.server_age import compute
        row = compute(db.db.conn, run_id, exp_id)
        if row is None:
            logger.warning("server age not stored: run %s has no start time", run_id)
            return
        cols = sorted(row)
        db.db.execute(
            "INSERT OR REPLACE INTO energy_validation_server_age (%s) VALUES (%s)"
            % (", ".join(cols), ", ".join("?" * len(cols))),
            tuple(row[c] for c in cols),
        )

    def _insert_serving_snapshots(self, db, run_id: int, result: dict) -> None:
        """
        serving_runtime_snapshots rows buffered by the harness sampler, with run_id.
        Missing fields stay NULL (MIC-1). No rows when no local engine answered.
        """
        rows = result.get("serving_snapshots") or []
        cols = ("run_id",) + self._SNAPSHOT_COLS
        sql = "INSERT INTO serving_runtime_snapshots (%s) VALUES (%s)" % (
            ", ".join(cols), ", ".join("?" * len(cols)))
        for row in rows:
            db.db.execute(sql, tuple([run_id] + [row.get(c) for c in self._SNAPSHOT_COLS]))
        if rows:
            logger.debug("serving snapshots stored: %d rows for run %s", len(rows), run_id)

    def _insert_engine_provenance(self, db, exp_id: int) -> None:
        """
        One energy_validation_engine_provenance row per experiment and serving
        instance (a restart mid experiment adds a row). Local providers only;
        written only when the extension table exists. Never raises: a failed
        match is stored with its match_method, an unresolved provider is logged.
        """
        table = "energy_validation_engine_provenance"
        if not db.db.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            logger.debug("engine provenance not stored: %s absent (extension inactive)", table)
            return
        from core.serving.engine_config import resolve
        from core.serving.engine_provenance import match_instance
        prov = db.db.conn.execute(
            "SELECT provider FROM experiments WHERE exp_id = ?", (exp_id,)).fetchone()
        cfg = resolve(prov[0] if prov else None)
        if not cfg or not cfg.get("endpoint"):
            return   # remote or cloud provider: no local process to identify
        try:
            row = match_instance(cfg["endpoint"])
        except Exception as exc:   # provenance must never cost a run (EPS-1)
            logger.warning("engine provenance not recorded for exp %s: %s", exp_id, exc)
            return
        if row is None:
            return
        # Same instance already recorded for this experiment: one row, not one per run
        if db.db.conn.execute(
                "SELECT 1 FROM energy_validation_engine_provenance WHERE exp_id = ? "
                "AND IFNULL(server_instance_id, '') = ? AND match_method = ?",
                (exp_id, row["server_instance_id"] or "", row["match_method"])).fetchone():
            return
        cols = ["exp_id"] + sorted(row)
        db.db.execute(
            "INSERT INTO energy_validation_engine_provenance (%s) VALUES (%s)"
            % (", ".join(cols), ", ".join("?" * len(cols))),
            tuple([exp_id] + [row[c] for c in sorted(row)]),
        )

    def _score_run(self, db, run_id: int, hw_id) -> None:
        """
        Score run quality and insert into run_quality table.
        Mirrors ExperimentRunner._validate_run() exactly.
        hw_id may be None for retry-path calls — scorer handles gracefully.
        """
        from core.utils.quality_scorer import QualityScorer

        run = db.get_run(run_id)
        hardware_hash = "default"
        if hw_id is not None:
            hw_rows = db.db.execute(
                "SELECT hardware_hash FROM hardware_config WHERE hw_id = ?", (hw_id,)
            )
            if hw_rows:
                hardware_hash = hw_rows[0]["hardware_hash"]

        scorer = QualityScorer()
        valid, score, reason = scorer.compute(run or {}, hardware_hash)
        db.db.execute(
            """INSERT OR REPLACE INTO run_quality
               (run_id, experiment_valid, quality_score, rejection_reason, quality_version)
               VALUES (?, ?, ?, ?, ?)""",
            (run_id, valid, score, reason, scorer.VERSION),
        )

    def _insert_samples(self, db, run_id: int, result: dict) -> None:
        """
        Insert all sample tables for one run.

        Handles old tuple format for backward compat with pre-Chunk-2 energy samples.
        aggregate_run_stats + update_run_stats called inside thermal block — mirrors
        save_pair() exactly so aggregated hardware stats are always populated.
        """
        # Energy samples — convert old tuple format if present
        if "energy_samples" in result:
            converted = self._convert_energy_samples(result["energy_samples"])
            if converted:
                db.insert_energy_samples(run_id, converted)

        # From here: the save_pair per run block (source of truth), so every
        # execution path persists the same tables (EPS-1, G77). Each step is a
        # no op when the harness did not produce its input on this platform.
        if result.get("gpu_samples"):
            db.insert_gpu_samples(run_id, result["gpu_samples"])
            self._insert_gpu_processes(db, run_id, result["gpu_samples"])
            try:
                # Late import: experiment_runner imports this module.
                from core.execution.experiment_runner import _convert_gpu_to_telemetry
                telemetry = _convert_gpu_to_telemetry(result["gpu_samples"])
                if telemetry:
                    db.insert_device_telemetry(run_id, telemetry)
            except Exception as _e:
                logger.warning("device_telemetry insert failed run_id=%d: %s", run_id, _e)
                _capture(_e, "ALEMS-PERS-0101")
        # v2 and SPBM are independent keys, as in save_pair; the harness fills
        # at most one of them on any platform.
        if result.get("v2_samples"):
            db.insert_energy_samples_v2(run_id, result["v2_samples"])
        if result.get("legacy_samples"):
            db.insert_energy_samples(run_id, result["legacy_samples"])
        if result.get("spbm_samples"):
            db.insert_energy_samples_v2(run_id, result["spbm_samples"])
        if result.get("rail_result"):
            try:
                db.insert_power_rail_samples(run_id, result["rail_result"].samples)
                # Limits come from power*_cap; channel readings have their own table. run_power_limits is no
                # longer written: until 2026-12-30 it held channel readings under the name of limits.
                db.insert_run_power_caps(run_id, result["rail_result"].caps_snapshot)
                db.insert_run_power_channel_readings(run_id, result["rail_result"].channel_readings)
            except Exception as _e:
                logger.warning("power_rail insert failed run_id=%d: %s", run_id, _e)
                _capture(_e, "ALEMS-PERS-0102")

        if "cpu_samples" in result:
            db.insert_cpu_samples(run_id, result["cpu_samples"])

        # One summary cpu_samples row where turbostat is absent (save_pair 16D3):
        # aarch64 from ARM PMU counters, Darwin from KPerf. x86 wrote rows above.
        self._insert_summary_cpu_row(db, run_id, result)

        # 16D3: ARM — no PerformanceCounters object available in result dict here
        # (unlike experiment_runner.py's linear_result/agentic_result). The retry
        # path that calls insert_one_run() does not currently carry raw perf
        # counters through to this layer. cpu_idle_states still works on both
        # platforms below since it only needs cpu_samples (x86) or sysfs (ARM).
        _rp_arch = _get_platform_arch()

        # cpu_idle_states: ARM path — cpuidle sysfs cumulative residency
        if _rp_arch == "aarch64":
            try:
                db.cpu_idle.write_from_cpuidle_sysfs(run_id, platform="grace_aarch64")
            except Exception as _e:
                logger.warning("cpu_idle_states ARM insert failed run_id=%d: %s", run_id, _e)
                _capture(_e, "ALEMS-PERS-0103")
        else:
            # cpu_idle_states: x86 path — prefer turbostat, fall back to cpuidle sysfs
            # AMD Zen 2 turbostat crashes (SIGABRT in rapl_perf_init), cpu_samples
            # is empty. cpuidle sysfs verified working on AMD. Vendor check added
            # here because this site (unlike experiment_runner) hardcoded intel.
            try:
                _is_amd = False
                try:
                    with open("/proc/cpuinfo") as _f:
                        _is_amd = "AuthenticAMD" in _f.read()
                except (IOError, OSError):
                    _is_amd = False
                _idle_platform = "amd_x86_64" if _is_amd else "intel_x86_64"
                _cpu_samples = result.get("cpu_samples", [])
                if _cpu_samples:
                    db.cpu_idle.write_from_turbostat(
                        run_id,
                        _cpu_samples,
                        platform=_idle_platform,
                    )
                elif os.path.exists("/sys/devices/system/cpu/cpu0/cpuidle/state0"):
                    db.cpu_idle.write_from_cpuidle_sysfs(run_id, platform=_idle_platform)
                else:
                    logger.info("cpu_idle_states: no turbostat data and no cpuidle sysfs, skipping run_id=%d", run_id)
            except Exception as _e:
                logger.warning("cpu_idle_states x86 insert failed run_id=%d: %s", run_id, _e)
                _capture(_e, "ALEMS-PERS-0104")

        # 16D2a: cooling_samples — end-of-run snapshot
        try:
            import socket as _socket_cool
            db.cooling.snapshot_cooling_state(run_id, _socket_cool.gethostname().lower())
        except Exception as _e:
            logger.warning("cooling_samples insert failed run_id=%d: %s", run_id, _e)
            _capture(_e, "ALEMS-PERS-0106")

        if "interrupt_samples" in result:
            db.insert_interrupt_samples(run_id, result["interrupt_samples"])

        if "io_samples" in result:
            db.insert_io_samples(run_id, result["io_samples"])

        if "thermal_samples" in result:
            db.insert_thermal_samples(run_id, result["thermal_samples"])
            # Thermal V2 per zone rows, as save_pair and save_single (G74).
            try:
                import socket as _socket_v2
                db.thermal.insert_thermal_samples_v2(
                    run_id, result["thermal_samples"], _socket_v2.gethostname().lower(),
                )
            except Exception as _e:
                logger.warning("thermal_samples_v2 insert failed run_id=%d: %s", run_id, _e)
                _capture(_e, "ALEMS-PERS-0105")

        # One aggregation and derivation for every path, always run (G83, 11.3).
        finalize_run_stats(db, run_id, result)

    def _insert_summary_cpu_row(self, db, run_id: int, result: dict) -> None:
        """
        Insert one summary cpu_samples row on aarch64 or Darwin (save_pair 16D3).

        The row spans the run window, read from the runs row just inserted.
        Never raises: a failed summary row must not abort the run (PAC-4).
        """
        import platform as _platform
        from core.execution.arm_cpu_sample_builder import _build_arm_cpu_sample_row
        from core.execution.darwin_cpu_sample_builder import _build_darwin_cpu_sample_row

        if _get_platform_arch() == "aarch64":
            row = _build_arm_cpu_sample_row(run_id, result)
        elif _platform.system() == "Darwin":
            row = _build_darwin_cpu_sample_row(run_id, result)
        else:
            return
        if not row:
            return
        run = db.get_run(run_id)
        if run:
            row["sample_start_ns"] = run.get("start_time_ns")
            row["sample_end_ns"] = run.get("end_time_ns")
            row["timestamp_ns"] = run.get("end_time_ns")
            # the summary row spans the run on every platform (was Darwin only)
            row["interval_ns"] = (run.get("end_time_ns") or 0) - (run.get("start_time_ns") or 0)
        try:
            db.insert_cpu_samples(run_id, [row])
        except Exception as _e:
            logger.warning("summary cpu_samples insert failed run_id=%d: %s", run_id, _e)
            _capture(_e, "ALEMS-PERS-0107")

    def _insert_gpu_processes(self, db, run_id, gpu_samples):
        # type: (Any, int, list) -> None
        """Processes that held the GPU inside the GPU sample window (schema 140); never fails the run."""
        try:
            from core.readers.gpu_collector import take_process_samples
            procs = take_process_samples(min(s.sample_start_ns for s in gpu_samples),
                                         max(s.sample_end_ns for s in gpu_samples))
            if procs:
                db.insert_gpu_process_samples(run_id, procs)
        except Exception as _e:
            logger.warning("gpu_process_samples insert failed run_id=%d: %s", run_id, _e)

    def _insert_after_commit(self, db, run_id: int, result: dict) -> None:
        """
        NIC samples, then SPBM and network ETLs, after the sample transaction.

        _insert_nic_samples commits on its connection, so it must not run inside
        the transaction; the ETLs read committed rows only. Same connection as
        the adapter (no second writer connection).
        """
        try:
            conn = db.db.conn
        except AttributeError:
            conn = getattr(db, "conn", None)
        from core.execution.experiment_runner import _insert_nic_samples  # late: cycle
        if result.get("nic_samples"):
            _insert_nic_samples(db, run_id, result["nic_samples"], conn=conn)
        # Transitional: core imports scripts here, as before (CH39-3, G81, 39.5.5).
        try:
            from scripts.etl.gpu_spbm_etl import process_one as _pgs
            _pgs(run_id, conn)
        except Exception as _e:
            logger.warning("gpu_spbm_etl failed run_id=%d: %s", run_id, _e)
            _capture(_e, "ALEMS-ETL-0101")
        try:
            from scripts.etl.spbm_telemetry_etl import process_run as _pst
            _pst(run_id, result, conn)
        except Exception as _e:
            logger.warning("spbm_telemetry_etl failed run_id=%d: %s", run_id, _e)
            _capture(_e, "ALEMS-ETL-0102")
        try:
            from scripts.etl.network_energy_etl import process_run as _pne
            _pne(run_id, conn)
        except Exception as _e:
            logger.warning("network_etl failed run_id=%d: %s", run_id, _e)
            _capture(_e, "ALEMS-ETL-0103")

    def _link_tool_failures(self, db, run_id: int) -> None:
        """
        B7b: link tool_failure_events of this run's attempts to the failed tool
        call they came from. Recorded before events existed, so the link is
        filled here, after _insert_events. Harness level failures (no failed
        tool call event) stay unlinked, which is correct.
        """
        try:
            db.db.execute(
                """UPDATE tool_failure_events
                   SET orchestration_event_id = (
                       SELECT oe.event_id FROM orchestration_events oe
                       WHERE oe.attempt_id = tool_failure_events.attempt_id
                         AND oe.event_type = 'tool_call' AND oe.tool_success = 0
                         AND (oe.tool_name = tool_failure_events.tool_name
                              OR tool_failure_events.tool_name = 'harness')
                       ORDER BY oe.start_time_ns DESC LIMIT 1)
                   WHERE orchestration_event_id IS NULL
                     AND attempt_id IN (SELECT DISTINCT attempt_id FROM orchestration_events
                                        WHERE run_id = ? AND attempt_id IS NOT NULL)""",
                (run_id,))
        except Exception as e:
            logger.error("link tool failures failed run_id=%d: %s", run_id, e)

    def _insert_events(self, db, run_id: int, result: dict) -> None:
        """
        Insert orchestration events and LLM interactions.

        LLM interactions key is pending_interactions — run_id stamped per row
        because harness does not know run_id at capture time.
        """
        # Same key fallback execute_goal used; inserted exactly once (G82).
        events = (result.get("orchestration_events")
                  or (result.get("execution") or {}).get("events")
                  or result.get("events"))
        if events:
            db.insert_orchestration_events(run_id, events)

        # pending_interactions — harness key for not-yet-persisted LLM calls
        if result.get("pending_interactions"):
            for interaction in result["pending_interactions"]:
                interaction["run_id"] = run_id  # stamp run_id before insert
                db.insert_llm_interaction(interaction)

    def _run_post_etl(self, db, run_id: int, stages=None) -> None:
        """
        Run full ETL chain for one run. Same order as save_pair().
        All ETL functions are idempotent — safe to rerun on same run_id.
        Sync only — no async, no threads (confirmed: experiment_runner has zero async).
        """
        with _stage(stages, "etl_phase"):
            # writer contract (C3, G77): the ETL uses the one writer connection,
            # a second connection missed the first attempt's events (F3)
            compute_phase_attribution(run_id, conn=db.db.conn)  # step 1: event_energy_uj on orchestration_events
        with _stage(stages, "etl_hardware"):
            aggregate_hardware_metrics(run_id, conn=db.db.conn)      # step 2: run aggregate columns
        with _stage(stages, "attribution"):
            populate_tool_failure_wasted_energy(run_id)  # step 3: copy event_energy_uj → tfe.wasted_energy_uj
            from core.attribution.energy_parts import compute_energy_parts
            compute_energy_parts(run_id, conn=db.db.conn)           # step 4b first: the CPU part is the split's base
            compute_energy_attribution(run_id, conn=db.db.conn)      # step 4: reads tfe for failed_tool_energy_uj
            populate_ttft_tpot(run_id, conn=db.db.conn)              # step 5: token timing metrics
            refresh_task_energy(run_id, conn=db.db.conn)             # step 4c: wall, attempt and goal energy


    def _apply_duration_fix(self, run_id: int, result: dict) -> None:
        """
        Apply duration correction. Mirrors save_pair() fix block exactly.

        fix_run_with_pretask used when pre-task RAPL snapshot exists.
        fix_run used otherwise. Never skip — duration fix affects energy attribution.
        """
        ml = result.get("ml_features", {})
        if ml.get("rapl_before_pretask") is not None:
            fix_run_with_pretask(
                run_id,
                ml.get("rapl_before_pretask"),
                ml.get("rapl_after_task"),
                ml.get("pre_task_duration_sec", 0.0),
                ml.get("post_task_duration_sec", 0.0),
                ml.get("cpu_frac_pre", 0.0),
                ml.get("cpu_frac_post", 0.0),
                rapl_at_t1=ml.get("rapl_at_t1"),
            )
        else:
            fix_run(run_id)

    def _compute_residual(self, run_id: int, db: object) -> None:
        # type: (int, object) -> None
        """Populate attribution_residual. Transitional raw conn (B39-4c-1)."""
        try:
            conn = db.db.conn
        except AttributeError:
            conn = getattr(db, "conn", None)
        if conn is None:
            logger.warning("_compute_residual: no conn for run_id=%d", run_id)
            _capture_msg("residual step has no store connection", "ALEMS-ATTR-0001")
            return
        compute_conservation_residual(run_id, conn)
        
    def _convert_energy_samples(self, samples: list) -> list:
        """
        Convert energy samples to dict format.

        Handles backward compat with old tuple format (timestamp, energy_dict)
        from pre-Chunk-2 harness. New dict format passed through unchanged.
        """
        converted = []
        for sample in samples:
            if isinstance(sample, dict):
                # Chunk 2+ format — use directly
                converted.append(sample)
            elif len(sample) == 2 and isinstance(sample[1], dict):
                # Old tuple format — convert to dict
                timestamp, energy_dict = sample
                converted.append({
                    "timestamp_ns":     int(timestamp * 1_000_000_000),
                    # Missing rail is NULL, never 0 (MIC-1); 0 only inside arithmetic.
                    "pkg_energy_uj":    energy_dict.get("package-0"),
                    "core_energy_uj":   energy_dict.get("core"),
                    "uncore_energy_uj": energy_dict.get("uncore"),
                    "dram_energy_uj":   energy_dict.get("dram"),
                })
        return converted



# Module-level singleton — stateless, safe to share
_persistence = RunPersistenceService()


def insert_one_run(
    db,
    exp_id: int,
    hw_id: int,
    result: dict,
    workflow_type: str,
    rep_num: int,
) -> Optional[int]:
    """
    Module-level convenience wrapper around RunPersistenceService.insert_one_run().

    Both ExperimentRunner and GoalExecutionManager import this function —
    no need to instantiate the service directly.
    """
    return _persistence.insert_one_run(db, exp_id, hw_id, result, workflow_type, rep_num)


def persist_raw(db, exp_id, hw_id, result, workflow_type, rep_num, stages=None):
    """Module wrapper: stage 1 of one attempt run (G137); stages per 39.5.2c."""
    return _persistence.persist_raw(db, exp_id, hw_id, result, workflow_type, rep_num,
                                    stages=stages)


def run_derived(db, run_id, result, stages=None):
    """Module wrapper: stage 2 of one committed run (G137); stages per 39.5.2c."""
    return _persistence.run_derived(db, run_id, result, stages=stages)


# Boundary marks: name, key of the counter reads in ml_features, key of the wall stamp.
_BOUNDARY_MARKS = (("before", "rapl_before_pretask", "start_time_ns"),
                   ("t0", "rapl_at_t0", "task_start_ns"),
                   ("t1", "rapl_at_t1", "task_end_ns"),
                   ("after", "rapl_after_task", "end_time_ns"))


def _counter_domains(catalog):
    """native key -> domain_id for keys that name exactly one cumulative domain."""
    seen = {}
    for domain_id, reader_keys in catalog:
        for key in (reader_keys or "").split(","):
            key = key.strip()
            if key:
                seen.setdefault(key, []).append(domain_id)
    return {k: (v[0] if len(v) == 1 else None) for k, v in seen.items()}


def boundary_read_rows(run_id, ml, catalog):
    """
    Rows (run_id, mark, source, native_key, domain_id, value_uj, mark_wall_ns) for every
    cumulative counter read at the four marks. A reader key that is not a cumulative
    domain of the catalog (a power rail, an unknown key) is not a counter and is skipped.
    The GPU counter read at each mark (ml["boundary_gpu_uj"]) is stored as source gpu_counter.
    """
    domains = _counter_domains(catalog)
    rows = []
    for mark, reads_key, wall_key in _BOUNDARY_MARKS:
        reads = ml.get(reads_key)
        wall = ml.get(wall_key)
        if hasattr(reads, "items"):
            for key, value in reads.items():
                if key in domains and value is not None:
                    rows.append((run_id, mark, "energy_reader", key, domains[key], int(value), wall))
        gpu = (ml.get("boundary_gpu_uj") or {}).get(mark)
        if gpu is not None:
            rows.append((run_id, mark, "gpu_counter", "gpu_dcgm", domains.get("gpu_dcgm"), int(gpu), wall))
    return rows


# ---------------------------------------------------------------------------
# SPEC 46.17: engine phase timing join after the derived stages, on every run path (EPS-1).
# Wraps the module function and any class method of the same name; the collector
# guards against a double call per run. Never raises into the run path.
# ---------------------------------------------------------------------------
def _engine_timing_hook(db, run_id):
    """Join engine trace spans to this run's LLM calls (core/llm/engine_timing)."""
    try:
        from core.llm.engine_timing import fill_run_with_db
        fill_run_with_db(db, run_id)
        from core.attribution.run_context import fill_run_context  # 46.18d: manifest and goal context
        fill_run_context(db, run_id)
        # 46.18c2c: verified fields moved to goal_tracker.finish_goal (winning attempt known there)
        # 46.18c2f: stale fill_verified call removed (it raised NameError, logged as an engine timing warning)
    except Exception as _exc:  # DC-3: logged, run continues
        import logging as _lg
        _lg.getLogger(__name__).warning("engine timing hook failed for run %s: %s", run_id, _exc)


_run_derived_pre_46_17 = run_derived


def run_derived(db, run_id, result, stages=None):  # noqa: F811
    """run_derived followed by the engine timing join (SPEC 46.17)."""
    out = _run_derived_pre_46_17(db, run_id, result, stages=stages)
    _engine_timing_hook(db, run_id)
    return out


def _wrap_method_46_17(cls):
    orig = cls.__dict__["run_derived"]

    def run_derived(self, db, run_id, result, stages=None):
        out = orig(self, db, run_id, result, stages=stages)
        _engine_timing_hook(db, run_id)
        return out
    run_derived.__doc__ = orig.__doc__
    cls.run_derived = run_derived


for _cls in [o for o in list(globals().values()) if isinstance(o, type) and "run_derived" in o.__dict__]:
    _wrap_method_46_17(_cls)