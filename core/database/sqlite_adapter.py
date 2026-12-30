#!/usr/bin/env python3
"""
================================================================================
SQLITE ADAPTER – SQLite implementation of DatabaseInterface
================================================================================

PURPOSE:
    Implements the DatabaseInterface for SQLite. This adapter handles all
    SQLite-specific connection details, query execution, and data insertion.

WHY THIS EXISTS:
    - Separates SQLite-specific code from the rest of the application
    - Makes it easy to switch to PostgreSQL later
    - Centralizes all SQLite pragmas and settings
    - Implements the adapter pattern for database flexibility

UNITS AND ASSUMPTIONS:
    - All time values are in nanoseconds
    - All energy values are in microjoules
    - SQLite connection uses Row factory for dict-like access
    - Foreign keys must be enabled for data integrity
    - WAL journal mode for better concurrency

AUTHOR: Deepak Panigrahy
================================================================================
"""

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .base import DatabaseError, DatabaseInterface
from .schema import (CREATE_STAGE_GRAPH, CREATE_STAGE_EVENT, CREATE_SANDBOX_IDENTITY, CREATE_CPU_SAMPLES, CREATE_ENERGY_SAMPLES, CREATE_RUN_QUALITY, CREATE_SAMPLER_STATS,
                     CREATE_SAFETY_GUARD, CREATE_RUN_EXECUTIONS, CREATE_CAMPAIGN_RUNS, CREATE_CAMPAIGN_EVENTS,
                     CREATE_SPANS, CREATE_SPAN_PLACEMENTS, CREATE_SPAN_LINKS,
                     CREATE_SPAN_EVENTS, CREATE_SPAN_ATTRIBUTES, CREATE_SPAN_ANNOTATIONS,
                     CREATE_ATTRIBUTION_RESIDUAL,
                     CREATE_OUTLIER_DETECTION_CONFIG, CREATE_RUN_OUTLIERS,
                     CREATE_V_RUNS_CLEAN, CREATE_V_RUNS_UNFILTERED,
                     CREATE_ANALYSIS_DOMAIN_CONFIG, CREATE_METRIC_ANALYSIS_DOMAINS,
                     CREATE_ANALYSIS_VIEW_CONFIG,
                     CREATE_V_RUNS_CLEAN_ENERGY, CREATE_V_RUNS_MEASURED_ENERGY,
                     CREATE_V_RUNS_CLEAN_CPU, CREATE_V_RUNS_MEASURED_CPU,
                     CREATE_V_RUNS_CLEAN_THERMAL, CREATE_V_RUNS_MEASURED_THERMAL,
                     CREATE_V_RUNS_CLEAN_LLM, CREATE_V_RUNS_MEASURED_LLM,
                     CREATE_V_RUNS_CLEAN_ORCHESTRATION, CREATE_V_RUNS_MEASURED_ORCHESTRATION,
                     CREATE_V_RUNS_CLEAN_SYSTEM, CREATE_V_RUNS_MEASURED_SYSTEM,
                     CREATE_IDLE_BASELINE_DOMAINS, CREATE_V_IDLE_BASELINES,
                     CREATE_V_IDLE_BASELINE_DOMAINS, CREATE_V_PLATFORM_BASELINE_SUMMARY,
                     CREATE_GPU_SAMPLES, CREATE_GPU_CONFIG, CREATE_GPU_PROCESS_SAMPLES, CREATE_RESCORE_JUDGMENTS,
                     CREATE_ENERGY_SOURCES, CREATE_ENERGY_DOMAINS,
                     CREATE_ENERGY_SAMPLES_V2, CREATE_ENERGY_SAMPLE_DOMAINS,
                     CREATE_ENERGY_DERIVED_METRICS, CREATE_DEVICE_TELEMETRY,
                     CREATE_PLATFORM_DOMAIN_RELATIONSHIPS, CREATE_V_ENERGY_VIEW,
                     CREATE_POWER_RAILS, CREATE_POWER_LIMITS,
                     CREATE_POWER_RAIL_SAMPLES, CREATE_RUN_POWER_LIMITS,
                     CREATE_RUN_POWER_CAPS, CREATE_RUN_POWER_CHANNEL_READINGS,
                     CREATE_POWER_LIMIT_EVENTS,                     
                     CREATE_ENVIRONMENT_CONFIG, CREATE_FIRMWARE_CONFIG, CREATE_EVENTS_INDEXES, CREATE_FAILURE_TAXONOMY, CREATE_RECOVERY_TAXONOMY,
                     CREATE_EXPERIMENTS, CREATE_EXPERIMENT_TYPE_TRIGGERS,CREATE_HARDWARE_CONFIG, CREATE_FAILURE_INJECTION_LOG,
                     CREATE_FAILURE_COST_PROFILE, CREATE_EAR_TABLES,
                     CREATE_RECOVERY_EVENTS,
                     CREATE_STATE_REUSE,  CREATE_SERVING_RUNTIME_SNAPSHOTS,
                     CREATE_GOAL_EXECUTION, CREATE_GOAL_ATTEMPT,CREATE_ETL_QUEUE,
                     CREATE_RETRY_POLICY, CREATE_TASK_RETRY_OVERRIDE,
                     CREATE_HALLUCINATION_EVENTS, CREATE_OUTPUT_QUALITY, CREATE_OUTPUT_QUALITY_JUDGES, CREATE_GOAL_OUTPUT,
                     CREATE_TOOL_FAILURE_EVENTS,CREATE_TASK_QUALITY_CONFIG,
                     CREATE_IDLE_BASELINES, CREATE_INTERRUPT_SAMPLES,
                     CREATE_LLM_INTERACTIONS, CREATE_ML_VIEW,
                     CREATE_ORCHESTRATION_ANALYSIS,
                     CREATE_ORCHESTRATION_EVENTS, CREATE_RUNS,
                     CREATE_RUNS_INDEXES, CREATE_TAX_INDEXES, CREATE_NATURAL_KEY_INDEXES,
                     CREATE_TAX_SUMMARY, TASK_CATEGORIES_SCHEMA,
                     THERMAL_SAMPLES_SCHEMA, CREATE_RESEARCH_METRICS_VIEW, ENERGY_SAMPLES_WITH_POWER_VIEW,
                     CREATE_MEASUREMENT_METHOD_REGISTRY,
                     CREATE_METHOD_REFERENCES,
                     CREATE_MEASUREMENT_METHODOLOGY,
                     CREATE_METRIC_DISPLAY_REGISTRY,
                     CREATE_QUERY_REGISTRY,
                     CREATE_STANDARDIZATION_REGISTRY,
                     CREATE_SCHEMA_NAMESPACE_TABLES, CREATE_ENERGY_VALIDATION_DCGM_COVERAGE, CREATE_RUN_BOUNDARY_READS, CREATE_RUN_ENERGY_PARTS,
                     CREATE_EVAL_CRITERIA,
                     CREATE_COMPONENT_REGISTRY,
                     CREATE_PAGE_CONFIGS,
                     CREATE_PAGE_SECTIONS,
                     CREATE_PAGE_METRIC_CONFIGS,
                     CREATE_AUDIT_LOG,
                     CREATE_PAGE_TEMPLATES,
                     CREATE_IO_SAMPLES,
                     CREATE_ENERGY_ATTRIBUTION,
                     CREATE_NORMALIZATION_FACTORS,
                     CREATE_ENERGY_NORMALIZED_VIEW,
                     CREATE_ATTRIBUTION_SUMMARY_VIEW,
                     CREATE_VIEW_GOAL_ENERGY_DECOMPOSITION,
                     CREATE_VIEW_FAILURE_ENERGY_TAXONOMY,
                     CREATE_VIEW_QUALITY_ENERGY_FRONTIER,
                     CREATE_VIEW_FRACTION_VERIFICATION,
                     CREATE_VIEW_OUTCOME_EFFICIENCY,
                     CREATE_SCHEMA_VERSION,
                     CREATE_ENGINE_PHASE_SPANS,
                     CREATE_MODEL_ALIASES,
                     CREATE_V_GUARD_REST_WINDOWS,
                     CREATE_V_INTER_GOAL_WINDOWS,
                     CREATE_V_RUN_GUARD_CONFIG,
                     CREATE_V_TOOL_FAILURE_CAUSE,
                     CREATE_ENERGY_NORMALIZED_VIEW, 
                     CREATE_ATTRIBUTION_SUMMARY_VIEW,
                     CREATE_THERMAL_ZONES, CREATE_COOLING_DEVICES,
                     CREATE_THERMAL_SAMPLES_V2, CREATE_COOLING_SAMPLES,
                     CREATE_CPU_IDLE_STATES, CREATE_V_THERMAL_CPU,
                     CREATE_CPU_IDLE_STATES, CREATE_V_THERMAL_CPU, CREATE_NETWORK_ENERGY_ATTRIBUTION,
                     CREATE_NIC_SAMPLES,
                     CREATE_EXTENSION_REGISTRY, CREATE_WRITER_IDEMPOTENCY,

                     )


class SQLiteAdapter(DatabaseInterface):
    """
    SQLite implementation of the database interface.

    This adapter handles all SQLite-specific operations including:
    - Connection management with appropriate pragmas
    - Transaction handling
    - Data insertion with SQLite-specific methods (lastrowid)
    - Batch inserts for performance
    - Schema creation with IF NOT EXISTS
    """

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize SQLite adapter with configuration.

        Args:
            config: Dictionary with SQLite settings:
                - path: Database file path
                - journal_mode: 'WAL', 'DELETE', etc. (default: 'WAL')
                - timeout: Connection timeout in seconds (default: 30)
                - detect_types: Enable type detection (default: 1)
        """
        self.config = config
        self.conn = None
        self._in_transaction = False

        # Set defaults
        self.config.setdefault("path", "data/experiments.db")
        self.config.setdefault("journal_mode", "WAL")
        self.config.setdefault("timeout", 30)
        self.config.setdefault("detect_types", 1)

    # ========================================================================
    # 1. CONNECTION MANAGEMENT
    # ========================================================================

    def connect(self) -> None:
        """Establish SQLite connection with proper settings."""
        try:
            db_path = self.config.get("path")
            timeout = self.config.get("timeout")

            # Ensure directory exists
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)

            # Connect with timeout
            self.conn = sqlite3.connect(
                db_path,
                timeout=timeout,
                detect_types=self.config.get("detect_types"),
                isolation_level=None,
            )

            # Use Row factory for dictionary-like access
            self.conn.row_factory = sqlite3.Row

            # Enable foreign key support (critical for data integrity)
            self.conn.execute("PRAGMA foreign_keys = ON")

            # Set journal mode for better concurrency
            journal_mode = self.config.get("journal_mode")
            self.conn.execute(f"PRAGMA journal_mode = {journal_mode}")

            # Set other performance pragmas
            self.conn.execute("PRAGMA synchronous = NORMAL")
            self.conn.execute("PRAGMA cache_size = -2000")  # 2MB cache

        except sqlite3.Error as e:
            raise DatabaseError(f"Failed to connect to SQLite: {e}")

    def close(self) -> None:
        """Close database connection."""
        if self.conn:
            self.conn.close()
            self.conn = None

    def execute(
        self, query: str, params: Union[tuple, dict, None] = None
    ) -> List[Dict[str, Any]]:
        """
        Execute a query and return results as dictionaries.

        Args:
            query: SQL query string with placeholders
            params: Parameters for the query

        Returns:
            List of dictionaries, each representing a row
        """
        if not self.conn:
            self.connect()

        try:
            if params is None:
                cursor = self.conn.execute(query)
            else:
                cursor = self.conn.execute(query, params)

            # Convert rows to dictionaries
            return [dict(row) for row in cursor.fetchall()]

        except sqlite3.Error as e:
            raise DatabaseError(f"Query execution failed: {e}\nQuery: {query}")

    def execute_many(self, query: str, params_list: List[Union[tuple, dict]]) -> int:
        """
        Execute a query multiple times with different parameters.
        Args:
            query: SQL query string
            params_list: List of parameter sets
        Returns:
            Number of rows affected
        """
        if not self.conn:
            raise DatabaseError("Database not connected. Call connect() first.")
        try:
            cursor = self.conn.executemany(query, params_list)
            return cursor.rowcount
        except sqlite3.Error as e:
            raise DatabaseError(f"Batch execution failed: {e}")

    # ========================================================================
    # 2. TRANSACTION HANDLING
    # ========================================================================

    def transaction(self) -> "SQLiteAdapter":
        """Begin a transaction. Legacy method - use context manager instead."""
        if not self.conn:
            self.connect()

        self.conn.execute("BEGIN TRANSACTION")
        self._in_transaction = True
        return self

    def commit(self) -> None:
        """Commit the current transaction."""
        if self._in_transaction and self.conn:
            self.conn.commit()
            self._in_transaction = False

    def rollback(self) -> None:
        """Rollback the current transaction."""
        if self._in_transaction and self.conn:
            self.conn.rollback()
            self._in_transaction = False

    # ========================================================================
    # 3. CONTEXT MANAGER SUPPORT
    # ========================================================================

    def __enter__(self):
        """Enter context manager - begin transaction."""
        if not self.conn:
            self.connect()
        self.conn.execute("BEGIN")
        self._in_transaction = True
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Exit context manager - commit or rollback."""
        try:
            if exc_type is None:
                # No exception - commit
                if self._in_transaction:
                    self.conn.commit()
            else:
                # Exception occurred - rollback
                if self._in_transaction:
                    self.conn.rollback()
        finally:
            self._in_transaction = False

    # ========================================================================
    # 4. TABLE CREATION
    # ========================================================================

    def create_tables(self) -> None:
        """Create all tables if they don't exist."""
        if not self.conn:
            self.connect()

        # ── MSC-5: Column additions for existing tables ───────────────
        # Must run BEFORE any executescript so indexes on new columns
        # don't fail on tables missing those columns.
        _col_additions = [
            ("migration_history",    "source",           "TEXT DEFAULT 'core'"),
            ("environment_config",   "fw_id",            "INTEGER REFERENCES firmware_config(fw_id)"),  # v143
            ("hardware_config",      "fw_id",            "INTEGER REFERENCES firmware_config(fw_id)"),  # v143
            ("llm_interactions",     "ttft_null_reason", "TEXT"),
            ("experiments",          "gpu_id",           "INTEGER REFERENCES gpu_config(gpu_id)"),
            ("spans",                "start_mono_ns",    "INTEGER"),
            ("spans",                "end_mono_ns",      "INTEGER"),
            ("spans",                "timing_quality",   "TEXT CHECK (timing_quality IN ('observed', 'derived', 'unknown'))"),
            ("spans",                "timing_source",    "TEXT"),
            ("spans",                "parent_source",    "TEXT CHECK (parent_source IN ('observed', 'inferred', 'default'))"),
            ("orchestration_events", "attempt_id",       "INTEGER REFERENCES goal_attempt(attempt_id)"),
            ("orchestration_events", "agent_id",         "INTEGER"),
            ("goal_attempt",         "started_at_ns",    "INTEGER"),
            ("goal_attempt",         "finished_at_ns",   "INTEGER"),
            # v136: CPU split ticks and server usage (MSC-5: fresh code on a store whose migrations have not run)
            ("energy_domains",       "split_role",
             "TEXT CHECK (split_role IS NULL OR split_role IN ('cpu', 'gpu', 'memory', 'other', 'view'))"),
            ("interrupt_samples",    "irq_ticks_start",         "INTEGER"),
            ("interrupt_samples",    "irq_ticks_end",           "INTEGER"),
            ("interrupt_samples",    "softirq_ticks_start",     "INTEGER"),
            ("interrupt_samples",    "softirq_ticks_end",       "INTEGER"),
            ("interrupt_samples",    "proc_stime_start",        "INTEGER"),
            ("interrupt_samples",    "proc_stime_end",          "INTEGER"),
            ("interrupt_samples",    "server_usage_usec_start", "INTEGER"),
            ("interrupt_samples",    "server_usage_usec_end",   "INTEGER"),
            # v138: task energy standard task_energy_v1
            ("runs",                 "wall_energy_uj",            "INTEGER"),
            ("runs",                 "wall_idle_uj",              "INTEGER"),
            ("runs",                 "wall_dynamic_uj",           "INTEGER"),
            ("runs",                 "wall_method",               "TEXT"),
            ("goal_attempt",         "task_energy_uj",            "INTEGER"),
            ("goal_attempt",         "task_dynamic_uj",           "INTEGER"),
            ("goal_attempt",         "wall_energy_uj",            "INTEGER"),
            ("goal_attempt",         "wall_dynamic_uj",           "INTEGER"),
            ("goal_execution",       "task_energy_uj",            "INTEGER"),
            ("goal_execution",       "task_dynamic_uj",           "INTEGER"),
            ("goal_execution",       "task_energy_successful_uj", "INTEGER"),
            ("goal_execution",       "task_energy_overhead_uj",   "INTEGER"),
            ("goal_execution",       "wall_energy_uj",            "INTEGER"),
            # v139: goal success under a declared criterion
            ("goal_execution",       "success_assessed",          "INTEGER CHECK(success_assessed IS NULL OR success_assessed IN (0, 1))"),
            ("goal_execution",       "success_criterion",         "TEXT"),
            ("goal_execution",       "success_assessed_by",       "TEXT"),
            # v140: engine timings per LLM call
            ("llm_interactions",     "prompt_cached_tokens",      "INTEGER CHECK(prompt_cached_tokens IS NULL OR prompt_cached_tokens >= 0)"),
            ("llm_interactions",     "prompt_eval_tokens",        "INTEGER CHECK(prompt_eval_tokens IS NULL OR prompt_eval_tokens >= 0)"),
            ("llm_interactions",     "prompt_eval_ms",            "REAL CHECK(prompt_eval_ms IS NULL OR prompt_eval_ms >= 0)"),
            ("llm_interactions",     "decode_ms",                 "REAL CHECK(decode_ms IS NULL OR decode_ms >= 0)"),
            ("llm_interactions",     "decode_tok_s",              "REAL CHECK(decode_tok_s IS NULL OR decode_tok_s >= 0)"),
            ("llm_interactions",     "engine_timings_json",       "TEXT"),
            ("llm_interactions", "engine_request_id", "TEXT"),
            ("llm_interactions", "engine_queue_ms", "REAL CHECK(engine_queue_ms IS NULL OR engine_queue_ms >= 0)"),
            ("llm_interactions", "engine_arrival_ns", "INTEGER"),
            ("llm_interactions", "engine_first_scheduled_ns", "INTEGER"),
            ("llm_interactions", "engine_first_token_ns", "INTEGER"),
            ("llm_interactions", "engine_last_token_ns", "INTEGER"),
            ("llm_interactions", "engine_prefill_active_ms", "REAL CHECK(engine_prefill_active_ms IS NULL OR engine_prefill_active_ms >= 0)"),
            ("llm_interactions", "engine_decode_active_ms", "REAL CHECK(engine_decode_active_ms IS NULL OR engine_decode_active_ms >= 0)"),
            ("llm_interactions", "engine_preemption_count", "INTEGER CHECK(engine_preemption_count IS NULL OR engine_preemption_count >= 0)"),
            ("llm_interactions", "engine_clock_uncertainty_ns", "INTEGER CHECK(engine_clock_uncertainty_ns IS NULL OR engine_clock_uncertainty_ns >= 0)"),
            ("llm_interactions", "engine_timing_source", "TEXT CHECK(engine_timing_source IS NULL OR engine_timing_source IN ('otel','metrics','response','log','pending','unavailable'))"),
            ("llm_interactions", "engine_timing_null_reason", "TEXT"),
            ("llm_interactions", "engine_timing_version", "TEXT"),
            ("llm_interactions", "finish_reason", "TEXT"),   # v149
            ("goal_attempt", "completed", "INTEGER CHECK(completed IS NULL OR completed IN (0, 1))"),
            ("goal_attempt", "verified_correct", "INTEGER CHECK(verified_correct IS NULL OR verified_correct IN (0, 1))"),
            ("goal_attempt", "infra_failure", "INTEGER CHECK(infra_failure IS NULL OR infra_failure IN (0, 1))"),
            ("goal_attempt", "verifier_failure", "INTEGER CHECK(verifier_failure IS NULL OR verifier_failure IN (0, 1))"),
            ("goal_attempt", "verifier_version", "TEXT"),
            ("goal_attempt", "verifier_evidence", "TEXT"),
            ("orchestration_events", "tool_args_json", "TEXT"),
            ("orchestration_events", "tool_result_json", "TEXT"),
            ("orchestration_events", "fixture_version", "TEXT"),
            ("runs", "tracing_mode", "TEXT"),
            ("runs", "engine_name", "TEXT"),
            ("runs", "engine_version", "TEXT"),
            ("runs", "model_revision", "TEXT"),
            ("runs", "model_precision", "TEXT"),
            ("runs", "serving_config_hash", "TEXT"),
            ("runs", "stub_snapshot_sha256", "TEXT"),
            ("goal_execution", "previous_goal_id", "INTEGER"),
            ("goal_execution", "inter_goal_pause_s", "REAL CHECK(inter_goal_pause_s IS NULL OR inter_goal_pause_s >= 0)"),
            ("goal_execution", "pre_goal_idle_temp_c", "REAL"),
            ("firmware_config", "backfilled", "INTEGER NOT NULL DEFAULT 0 CHECK (backfilled IN (0, 1))"),
            ("goal_attempt", "lead_in_s", "REAL CHECK(lead_in_s IS NULL OR lead_in_s >= 0)"),
            ("goal_execution",       "wall_dynamic_uj",           "INTEGER"),
            ("runs",                 "rapl_at_t0_uj",    "INTEGER"),
            ("thermal_samples",      "sensors_json",         "TEXT"),   # v129
            ("thermal_samples",      "sensor_quality_json",  "TEXT"),   # v129
            ("thermal_samples",      "catalog_sha256",       "TEXT"),   # v129
            ("thermal_samples",      "signals_json",          "TEXT"),  # v130
            ("thermal_samples",      "signal_catalog_sha256", "TEXT"),  # v130
            ("energy_domains",       "reader_keys",       "TEXT"),
            ("energy_domains",       "legacy_column",     "TEXT"),
            ("output_quality",       "task_category",     "TEXT"),
            ("task_quality_config",  "n_judges",          "INTEGER NOT NULL DEFAULT 1"),
            ("task_quality_config",  "judge_model_set",   "TEXT"),
            ("task_quality_config",  "rubric",            "TEXT"),
            ("task_quality_config",  "success_threshold", "REAL"),
            ("goal_execution",       "winning_attempt_id",
             "INTEGER REFERENCES goal_attempt(attempt_id)"),
            ("runs",                 "span_id",     "TEXT"),
            ("goal_execution",       "span_id",     "TEXT"),
            ("goal_attempt",         "span_id",     "TEXT"),
            ("orchestration_events", "span_id",     "TEXT"),
            ("llm_interactions",     "span_id",     "TEXT"),
            ("tool_failure_events",  "span_id",     "TEXT"),
            ("energy_sources",       "fidelity",    "TEXT NOT NULL DEFAULT 'MEASURED' CHECK (fidelity IN ('MEASURED','INFERRED','LIMITED'))"),
            ("energy_sources",       "error_bound", "TEXT"),
            ("energy_attribution",   "isolation_level", "TEXT DEFAULT 'exclusive'"),
            ("energy_attribution",   "idle_policy",     "TEXT DEFAULT 'legacy_baseline_subtraction'"),
            ("runs",                 "measurement_log_level",       "TEXT"),
            ("runs",                 "measurement_log_config_hash", "TEXT"),
            ("runs",                 "observability_overflow",      "INTEGER"),
            ("runs",                 "measurement_heartbeat_s",     "REAL"),
            ("experiments",          "declared_dedicated_machine",
             "INTEGER CHECK(declared_dedicated_machine IN (0, 1))"),
        ]
        for table, column, typedef in _col_additions:
            existing = [r[1] for r in
                self.conn.execute(f"PRAGMA table_info({table})").fetchall()]
            if existing and column not in existing:
                self.conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {typedef}"
                )
        self.conn.commit()

        # Execute each CREATE statement in order - NO transaction wrapper
        self.conn.execute(CREATE_EXPERIMENTS)
        self.conn.executescript(CREATE_EXPERIMENT_TYPE_TRIGGERS)
        self.conn.executescript(CREATE_FAILURE_TAXONOMY)
        self.conn.executescript(CREATE_RECOVERY_TAXONOMY)
        self.conn.executescript(CREATE_FAILURE_INJECTION_LOG)
        self.conn.executescript(CREATE_FAILURE_COST_PROFILE)
        self.conn.executescript(CREATE_EAR_TABLES)
        self.conn.executescript(CREATE_RECOVERY_EVENTS)
        self.conn.executescript(CREATE_STATE_REUSE)
        self.conn.executescript(CREATE_SERVING_RUNTIME_SNAPSHOTS)
        self.conn.executescript(CREATE_GOAL_EXECUTION)
        self.conn.executescript(CREATE_GOAL_ATTEMPT)
        self.conn.executescript(CREATE_ETL_QUEUE)
        self.conn.executescript(CREATE_RETRY_POLICY)
        self.conn.executescript(CREATE_TASK_RETRY_OVERRIDE)        
        self.conn.executescript(CREATE_TOOL_FAILURE_EVENTS)        
        self.conn.executescript(CREATE_HALLUCINATION_EVENTS)
        self.conn.executescript(CREATE_OUTPUT_QUALITY)
        self.conn.executescript(CREATE_OUTPUT_QUALITY_JUDGES) 
        self.conn.executescript(CREATE_TASK_QUALITY_CONFIG)
        self.conn.executescript(CREATE_SPANS)
        self.conn.executescript(CREATE_SPAN_PLACEMENTS)
        self.conn.executescript(CREATE_SPAN_LINKS)
        self.conn.executescript(CREATE_SPAN_EVENTS)
        self.conn.executescript(CREATE_SPAN_ATTRIBUTES)
        self.conn.executescript(CREATE_SPAN_ANNOTATIONS)
        self.conn.executescript(CREATE_ATTRIBUTION_RESIDUAL)
        self.conn.executescript(CREATE_GOAL_OUTPUT)
        self.conn.executescript(CREATE_OUTLIER_DETECTION_CONFIG)
        self.conn.executescript(CREATE_RUN_OUTLIERS)
        self.conn.executescript(CREATE_ANALYSIS_DOMAIN_CONFIG)
        self.conn.executescript(CREATE_METRIC_ANALYSIS_DOMAINS)
        self.conn.executescript(CREATE_ANALYSIS_VIEW_CONFIG)
        self.conn.executescript(CREATE_V_RUNS_CLEAN_ENERGY)
        self.conn.executescript(CREATE_V_RUNS_MEASURED_ENERGY)
        self.conn.executescript(CREATE_V_RUNS_CLEAN_CPU)
        self.conn.executescript(CREATE_V_RUNS_MEASURED_CPU)
        self.conn.executescript(CREATE_V_RUNS_CLEAN_THERMAL)
        self.conn.executescript(CREATE_V_RUNS_MEASURED_THERMAL)
        self.conn.executescript(CREATE_V_RUNS_CLEAN_LLM)
        self.conn.executescript(CREATE_V_RUNS_MEASURED_LLM)
        self.conn.executescript(CREATE_V_RUNS_CLEAN_ORCHESTRATION)
        self.conn.executescript(CREATE_V_RUNS_MEASURED_ORCHESTRATION)
        self.conn.executescript(CREATE_V_RUNS_CLEAN_SYSTEM)
        self.conn.executescript(CREATE_V_RUNS_MEASURED_SYSTEM)                
        self.conn.executescript(CREATE_V_RUNS_CLEAN)
        self.conn.executescript(CREATE_V_RUNS_UNFILTERED)               
        self.conn.execute(CREATE_HARDWARE_CONFIG)
        self.conn.execute(CREATE_IDLE_BASELINES)
        self.conn.execute(CREATE_RUNS)
        self.conn.executescript(CREATE_RUNS_INDEXES)
        self.conn.execute(CREATE_ORCHESTRATION_EVENTS)
        self.conn.executescript(CREATE_EVENTS_INDEXES)
        self.conn.execute(CREATE_TAX_SUMMARY)
        self.conn.executescript(CREATE_TAX_INDEXES)
        self.conn.executescript(CREATE_ENERGY_SAMPLES)
        self.conn.executescript(CREATE_CPU_SAMPLES)
        self.conn.executescript(CREATE_GPU_SAMPLES)
        self.conn.executescript(CREATE_GPU_PROCESS_SAMPLES)   # v140 (SC-6)
        self.conn.executescript(CREATE_RESCORE_JUDGMENTS)     # v141 (SC-6)
        # Unified multi-platform energy schema (SPEC_ENERGY_SCHEMA_V2)
        self.conn.executescript(CREATE_ENERGY_SOURCES)
        self.conn.executescript(CREATE_ENERGY_DOMAINS)
        self.conn.executescript(CREATE_ENERGY_SAMPLES_V2)
        self.conn.executescript(CREATE_ENERGY_SAMPLE_DOMAINS)
        self.conn.executescript(CREATE_ENERGY_DERIVED_METRICS)
        self.conn.executescript(CREATE_DEVICE_TELEMETRY)
        self.conn.executescript(CREATE_PLATFORM_DOMAIN_RELATIONSHIPS)
        self.conn.executescript(CREATE_V_ENERGY_VIEW)
        self.conn.executescript(CREATE_POWER_RAILS)
        self.conn.executescript(CREATE_POWER_LIMITS)
        self.conn.executescript(CREATE_POWER_RAIL_SAMPLES)
        self.conn.executescript(CREATE_RUN_POWER_LIMITS)
        self.conn.executescript(CREATE_RUN_POWER_CAPS)
        self.conn.executescript(CREATE_RUN_POWER_CHANNEL_READINGS)
        self.conn.executescript(CREATE_POWER_LIMIT_EVENTS)        
        self.conn.executescript(CREATE_GPU_CONFIG)
        self.conn.executescript(CREATE_INTERRUPT_SAMPLES)
        self.conn.executescript(TASK_CATEGORIES_SCHEMA)
        self.conn.executescript(THERMAL_SAMPLES_SCHEMA)
        self.conn.execute(CREATE_ML_VIEW)
        self.conn.execute(CREATE_ORCHESTRATION_ANALYSIS)
        self.conn.execute(CREATE_ENVIRONMENT_CONFIG)
        self.conn.executescript(CREATE_FIRMWARE_CONFIG)  # v143
        self.conn.executescript(CREATE_LLM_INTERACTIONS)
        self.conn.execute(CREATE_RESEARCH_METRICS_VIEW)
        self.conn.executescript(ENERGY_SAMPLES_WITH_POWER_VIEW)
        self.conn.executescript(CREATE_MEASUREMENT_METHOD_REGISTRY)
        self.conn.executescript(CREATE_METHOD_REFERENCES)
        self.conn.executescript(CREATE_MEASUREMENT_METHODOLOGY)
        # v61: normalized idle baseline domain storage + backward-compat views
        self.conn.executescript(CREATE_IDLE_BASELINE_DOMAINS)
        self.conn.executescript(CREATE_V_IDLE_BASELINES)
        self.conn.executescript(CREATE_V_IDLE_BASELINE_DOMAINS)
        self.conn.executescript(CREATE_V_PLATFORM_BASELINE_SUMMARY)
        self.conn.executescript(CREATE_METRIC_DISPLAY_REGISTRY)
        self.conn.executescript(CREATE_QUERY_REGISTRY)
        self.conn.executescript(CREATE_STANDARDIZATION_REGISTRY)
        self.conn.executescript(CREATE_EVAL_CRITERIA)
        self.conn.executescript(CREATE_COMPONENT_REGISTRY)
        self.conn.executescript(CREATE_PAGE_CONFIGS)
        self.conn.executescript(CREATE_PAGE_SECTIONS)
        self.conn.executescript(CREATE_PAGE_METRIC_CONFIGS)
        self.conn.executescript(CREATE_AUDIT_LOG)
        self.conn.executescript(CREATE_PAGE_TEMPLATES)
        self.conn.executescript(CREATE_IO_SAMPLES)
        self.conn.executescript(CREATE_ENERGY_ATTRIBUTION)
        self.conn.executescript(CREATE_NORMALIZATION_FACTORS)
        self.conn.executescript(CREATE_ENERGY_NORMALIZED_VIEW) 
        self.conn.executescript(CREATE_ATTRIBUTION_SUMMARY_VIEW)
        self.conn.executescript(CREATE_RUN_QUALITY)
        self.conn.executescript(CREATE_SAMPLER_STATS)  # sampling record per run (v122)  
        self.conn.executescript(CREATE_SAFETY_GUARD)  # safety guard record (v133)
        self.conn.executescript(CREATE_RUN_EXECUTIONS)  # run loop execution records (v135)
        self.conn.executescript(CREATE_CAMPAIGN_RUNS)  # campaign runner runs (v142)
        self.conn.executescript(CREATE_CAMPAIGN_EVENTS)  # campaign runner events (v142)
        self.conn.executescript(CREATE_VIEW_GOAL_ENERGY_DECOMPOSITION)
        self.conn.executescript(CREATE_VIEW_FAILURE_ENERGY_TAXONOMY)
        self.conn.executescript(CREATE_VIEW_QUALITY_ENERGY_FRONTIER)        
        self.conn.executescript(CREATE_VIEW_OUTCOME_EFFICIENCY)
        self.conn.executescript(CREATE_VIEW_FRACTION_VERIFICATION)
        self.conn.executescript(CREATE_SCHEMA_VERSION)
        self.conn.executescript(CREATE_ENGINE_PHASE_SPANS)  # SPEC 46.17 (SC-6)
        self.conn.executescript(CREATE_MODEL_ALIASES)  # 46.18e (SC-6)
        for _view in (CREATE_V_GUARD_REST_WINDOWS, CREATE_V_INTER_GOAL_WINDOWS, CREATE_V_RUN_GUARD_CONFIG,
                      CREATE_V_TOOL_FAILURE_CAUSE):  # 46.18d, 46.18c2, 46.18c3d views (SC-6)
            try:
                self.conn.executescript(_view)
            except Exception as _ve:  # a view over an extension table that is not created yet
                import logging as _lg
                _lg.getLogger(__name__).warning("view not created: %s", _ve)
        # Chunk 16D: Thermal V2 + Cooling + CPU Idle States — registry tables first (FK targets)
        self.conn.executescript(CREATE_THERMAL_ZONES)
        self.conn.executescript(CREATE_COOLING_DEVICES)
        self.conn.executescript(CREATE_THERMAL_SAMPLES_V2)
        self.conn.executescript(CREATE_COOLING_SAMPLES)
        self.conn.executescript(CREATE_CPU_IDLE_STATES)
        self.conn.executescript(CREATE_V_THERMAL_CPU)
        self.conn.executescript(CREATE_NETWORK_ENERGY_ATTRIBUTION)
        self.conn.executescript(CREATE_NIC_SAMPLES)
        # Extension registry table — tracks activated research extensions per machine.
        # Created as part of core schema so it exists on every install (35D).
        self.conn.executescript(CREATE_EXTENSION_REGISTRY)
        self.conn.executescript(CREATE_WRITER_IDEMPOTENCY)
        self.conn.executescript(CREATE_SANDBOX_IDENTITY)
        # C-EV stage tables (v120). stage_event references runs and stage_graph,
        # so both exist before this point; graph first.
        self.conn.executescript(CREATE_STAGE_GRAPH)
        self.conn.executescript(CREATE_STAGE_EVENT)
        self.conn.executescript(CREATE_SCHEMA_NAMESPACE_TABLES)
        self.conn.executescript(CREATE_ENERGY_VALIDATION_DCGM_COVERAGE)   # namespace energy_validation (B9)     
        self.conn.executescript(CREATE_RUN_BOUNDARY_READS)   # core: counter reads at before, t0, t1, after
        self.conn.executescript(CREATE_RUN_ENERGY_PARTS)     # core: energy per part and window (energy_parts_v1)
        # INV-D1 enforced by the store (v117). Last, because it needs every
        # sample, interaction and event table and its key columns to exist.
        # 46.22: old duplicate keys go to quarantine_duplicates so the indexes can build.
        from core.database.nk_dedupe import quarantine_nk_duplicates
        quarantine_nk_duplicates(self.conn)
        self.conn.executescript(CREATE_NATURAL_KEY_INDEXES)


        # Commit explicitly (DDL should be committed)
        self.conn.commit()

    # ========================================================================
    # 5. CORE DATA INSERTION
    # ========================================================================


    def _current_gpu_id(self) -> Optional[int]:
        """
        gpu_config row of this machine's GPU as last recorded (driver, VBIOS).

        gpu_config is unique per (gpu_index, gpu_hash) and a new row appears when
        driver or VBIOS change, so the newest row for the measured GPU is current.
        The measured GPU index comes from ALEMS_GPU_INDEX (~/.alemsrc); the
        default is the first device. NULL (MIC-1) when the table is empty or absent.
        """
        import os
        gpu_index = int(os.environ.get("ALEMS_GPU_INDEX", "0"))   # default: first device
        try:
            row = self.conn.execute(
                "SELECT gpu_id FROM gpu_config WHERE gpu_index = ? "
                "ORDER BY gpu_id DESC LIMIT 1", (gpu_index,)).fetchone()
        except sqlite3.Error as exc:
            import logging  # this module has no module level logger
            logging.getLogger(__name__).warning("gpu_id lookup failed: %s", exc)
            return None
        return row[0] if row else None

    def insert_experiment(self, experiment_data: Dict[str, Any]) -> int:
        """
        Insert a new experiment record with all fields including session tracking.
        """
        if not self.conn:
            self.connect()
        cursor = self.conn.execute(
            """
            INSERT INTO experiments (
                name, description, workflow_type, model_name, provider,
                model_id, execution_site, transport, remote_energy_available,
                task_name, country_code, group_id, status, started_at, runs_total,optimization_enabled,
                hw_id, env_id,experiment_type, experiment_goal, declared_dedicated_machine, gpu_id                 
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                experiment_data.get("name", "unnamed"),
                experiment_data.get("description", ""),
                experiment_data.get("workflow_type"),
                experiment_data.get("model_name"),
                experiment_data.get("provider"),
                experiment_data.get("model_id"),
                experiment_data.get("execution_site"),
                experiment_data.get("transport"),
                experiment_data.get("remote_energy_available", 0),                
                experiment_data.get("task_name"),
                experiment_data.get("country_code", "US"),
                experiment_data.get("group_id"),
                experiment_data.get("status", "pending"),
                experiment_data.get("started_at"),
                experiment_data.get("runs_total"),
                experiment_data.get("optimization_enabled", 0),
                experiment_data.get("hw_id"),
                experiment_data.get("env_id"),
                experiment_data.get("experiment_type", "normal"),
                experiment_data.get("experiment_goal"),
                experiment_data.get("declared_dedicated_machine"),   # 1, 0 or NULL (MIC-1)
                experiment_data.get("gpu_id", self._current_gpu_id()),   # driver/VBIOS link (v125)                
            ),
        )
        return cursor.lastrowid

    def insert_tool_failure(self, failure_data: dict) -> int:
        """
        Insert one tool_failure_events row.
 
        wasted_energy_uj is always NULL at insert time — energy_attribution_etl
        populates it after the run completes (SC-4 ETL pattern).
 
        Args:
            failure_data: Dict with keys matching tool_failure_events columns.
 
        Returns:
            failure_id (lastrowid) or None on error.
        """
        cursor = self.conn.execute(
            """
            INSERT INTO tool_failure_events (
                attempt_id, goal_id, orchestration_event_id,
                tool_name, failure_type, failure_phase,
                error_message, retry_attempted, retry_success,
                recovery_strategy, wasted_energy_uj
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                failure_data.get("attempt_id"),
                failure_data.get("goal_id"),
                failure_data.get("orchestration_event_id"),
                failure_data.get("tool_name"),
                failure_data.get("failure_type", "other"),
                failure_data.get("failure_phase"),
                failure_data.get("error_message"),
                failure_data.get("retry_attempted", 0),
                failure_data.get("retry_success", 0),
                failure_data.get("recovery_strategy"),
            ),
        )
        return cursor.lastrowid
    
    def insert_hardware(self, hardware_data: Dict[str, Any]) -> int:
        """
        Insert hardware configuration or return existing ID.
        Now supports hardware fingerprint fields and updates old records.
        """

        # Get hardware hash (may be None for old data)
        hw_hash = hardware_data.get("hardware_hash")

        # ============================================================
        # STEP 1: Try to find by hash (new method)
        # ============================================================
        if hw_hash:
            results = self.execute(
                "SELECT hw_id FROM hardware_config WHERE hardware_hash = ?", (hw_hash,)
            )
            if results:
                old_hw_id = results[0]["hw_id"]

        # ============================================================
        # STEP 2: Try to find by CPU model + cores (old record without hash)
        # ============================================================
        cpu_model = hardware_data.get("cpu_model")
        cpu_cores = hardware_data.get("cpu_cores")

        if cpu_model and cpu_cores:
            results = self.execute(
                "SELECT hw_id FROM hardware_config WHERE cpu_model = ? AND cpu_cores = ?",
                (cpu_model, cpu_cores),
            )
            if results:
                old_hw_id = results[0]["hw_id"]

                # UPDATE the old record with new columns
                self.execute(
                    """
                    UPDATE hardware_config SET
                        hardware_hash = ?,
                        hostname = ?,
                        cpu_model = ?,
                        cpu_cores = ?,
                        cpu_threads = ?,
                        cpu_architecture = ?,
                        cpu_vendor = ?,
                        cpu_family = ?,
                        cpu_model_id = ?,
                        cpu_stepping = ?,
                        has_avx2 = ?,
                        has_avx512 = ?,
                        has_vmx = ?,
                        gpu_model = ?,
                        gpu_driver = ?,
                        gpu_count = ?,
                        gpu_power_available = ?,
                        ram_gb = ?,
                        kernel_version = ?,
                        microcode_version = ?,
                        rapl_domains = ?,
                        rapl_has_dram = ?,
                        rapl_has_uncore = ?,
                        system_manufacturer = ?,
                        system_product = ?,
                        system_type = ?,
                        virtualization_type = ?,
                        detected_at = ?
                    WHERE hw_id = ?
                """,
                    (
                        hardware_data.get("hardware_hash"),
                        hardware_data.get("hostname"),
                        hardware_data.get("cpu_model"),
                        hardware_data.get("cpu_cores"),
                        hardware_data.get("cpu_threads"),
                        hardware_data.get("cpu_architecture"),
                        hardware_data.get("cpu_vendor"),
                        hardware_data.get("cpu_family"),
                        hardware_data.get("cpu_model_id"),
                        hardware_data.get("cpu_stepping"),
                        hardware_data.get("has_avx2"),
                        hardware_data.get("has_avx512"),
                        hardware_data.get("has_vmx"),
                        hardware_data.get("gpu_model"),
                        hardware_data.get("gpu_driver"),
                        hardware_data.get("gpu_count"),
                        hardware_data.get("gpu_power_available"),
                        hardware_data.get("ram_gb"),
                        hardware_data.get("kernel_version"),
                        hardware_data.get("microcode_version"),
                        hardware_data.get("rapl_domains"),
                        hardware_data.get("rapl_has_dram"),
                        hardware_data.get("rapl_has_uncore"),
                        hardware_data.get("system_manufacturer"),
                        hardware_data.get("system_product"),
                        hardware_data.get("system_type"),
                        hardware_data.get("virtualization_type"),
                        hardware_data.get("detected_at"),
                        old_hw_id,
                    ),
                )

                return old_hw_id

        # ============================================================
        # STEP 3: No match found - insert new record
        # ============================================================
        cursor = self.conn.execute(
            """
            INSERT INTO hardware_config (
                hardware_hash, hostname, cpu_model, cpu_cores, cpu_threads,
                cpu_architecture, cpu_vendor, cpu_family, cpu_model_id, cpu_stepping,
                has_avx2, has_avx512, has_vmx,
                gpu_model, gpu_driver, gpu_count, gpu_power_available,
                ram_gb, kernel_version, microcode_version,
                rapl_domains, rapl_has_dram, rapl_has_uncore,
                system_manufacturer, system_product, system_type, virtualization_type,
                detected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                hardware_data.get("hardware_hash"),
                hardware_data.get("hostname"),
                hardware_data.get("cpu_model"),
                hardware_data.get("cpu_cores"),
                hardware_data.get("cpu_threads"),
                hardware_data.get("cpu_architecture"),
                hardware_data.get("cpu_vendor"),
                hardware_data.get("cpu_family"),
                hardware_data.get("cpu_model_id"),
                hardware_data.get("cpu_stepping"),
                hardware_data.get("has_avx2"),
                hardware_data.get("has_avx512"),
                hardware_data.get("has_vmx"),
                hardware_data.get("gpu_model"),
                hardware_data.get("gpu_driver"),
                hardware_data.get("gpu_count"),
                hardware_data.get("gpu_power_available"),
                hardware_data.get("ram_gb"),
                hardware_data.get("kernel_version"),
                hardware_data.get("microcode_version"),
                hardware_data.get("rapl_domains"),
                hardware_data.get("rapl_has_dram"),
                hardware_data.get("rapl_has_uncore"),
                hardware_data.get("system_manufacturer"),
                hardware_data.get("system_product"),
                hardware_data.get("system_type"),
                hardware_data.get("virtualization_type"),
                hardware_data.get("detected_at"),
            ),
        )

        return cursor.lastrowid

    # ============================================================
    # NEW METHOD - ENVIRONMENT CONFIG (4 spaces indentation)
    # ============================================================
    # Columns written for one firmware state, in table order (v143)
    _FIRMWARE_COLS = (
        "firmware_hash", "hostname", "platform_class", "bios_vendor", "bios_version", "bios_date",
        "soc_firmware_version", "ec_version", "pd_firmware_version", "tpm_firmware_version",
        "cpu_microcode", "gpu_driver", "gpu_vbios", "smc_version", "boot_rom_version",
        "storage_firmware_json", "firmware_json", "sources_json", "method_id", "first_seen_utc_ns",
    )

    def insert_firmware_config(self, fw_data: dict) -> int:
        """
        Insert one firmware state or return the existing fw_id (firmware_fingerprint_v1).

        Args:
            fw_data: fingerprint dict from core.utils.firmware_fingerprint.collect();
                     missing fields are stored as NULL.

        Returns:
            fw_id of the row with this firmware_hash.
        """
        rows = self.execute("SELECT fw_id FROM firmware_config WHERE firmware_hash = ?",
                            (fw_data.get("firmware_hash"),))
        if rows:
            return rows[0]["fw_id"]  # states are never updated, only reused
        cols = self._FIRMWARE_COLS
        cursor = self.conn.execute(
            "INSERT INTO firmware_config (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
            tuple(fw_data.get(c) for c in cols),
        )
        return cursor.lastrowid

    def insert_environment_config(self, env_data: dict) -> int:
        """
        Insert environment configuration or return existing ID.

        Args:
            env_data: Dictionary with environment fields:
                - env_hash: Unique environment fingerprint
                - python_version, python_implementation
                - os_name, os_version, kernel_version
                - git_commit, git_branch, git_dirty
                - numpy_version, torch_version, transformers_version
                - container_runtime, container_image

        Returns:
            env_id: Primary key of existing or new record
        """
        env_hash = env_data.get("env_hash")

        # Check if exists
        if env_hash:
            results = self.execute(
                "SELECT env_id FROM environment_config WHERE env_hash = ?", (env_hash,)
            )
            if results:
                return results[0]["env_id"]

        # Insert new
        cursor = self.conn.execute(
            """
            INSERT INTO environment_config (
                env_hash, python_version, python_implementation,
                os_name, os_version, kernel_version,
                git_commit, git_branch, git_dirty,
                numpy_version, torch_version, transformers_version,
                container_runtime, container_image, schema_version, fw_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                env_data.get("env_hash"),
                env_data.get("python_version"),
                env_data.get("python_implementation"),
                env_data.get("os_name"),
                env_data.get("os_version"),
                env_data.get("kernel_version"),
                env_data.get("git_commit"),
                env_data.get("git_branch"),
                env_data.get("git_dirty"),
                env_data.get("numpy_version"),
                env_data.get("torch_version"),
                env_data.get("transformers_version"),
                env_data.get("container_runtime"),
                env_data.get("container_image"),
                env_data.get("schema_version"),
                env_data.get("fw_id"),  # v143
            ),
        )

        return cursor.lastrowid

    def insert_baseline(self, baseline_data: Dict[str, Any]) -> str:
        """
        Insert an idle baseline measurement.
        """
        import logging as _logging
        _logging.getLogger(__name__).debug(
            "insert_baseline keys %s, power_watts %s",
            list(baseline_data.keys()), baseline_data.get("power_watts"),
        )

        if not self.conn:
            self.connect()

        baseline_id = (
            baseline_data.get("baseline_id")
            or f"baseline_{int(datetime.now().timestamp())}"
        )

        # Extract nested dictionaries
        power = baseline_data.get("power_watts", {})
        std_dev = baseline_data.get("std_dev_watts", {})
        metadata     = baseline_data.get("metadata", {})
        gpu_method   = metadata.get("gpu_method")
        std_dev_json = __import__("json").dumps(std_dev)

        self.conn.execute(
            """
            INSERT OR IGNORE INTO idle_baselines
            (baseline_id, timestamp, package_power_watts, core_power_watts,
             uncore_power_watts, dram_power_watts, duration_seconds, sample_count,
             package_std, core_std, uncore_std, dram_std,
             governor, turbo, background_cpu, process_count, method,
             gpu_power_watts, gpu_std, gpu_method, std_dev_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?)
        """,
            (
                baseline_id,
                baseline_data.get("timestamp"),
                power.get("PACKAGE"),
                power.get("CORE", power.get("CPU_P")),
                power.get("UNCORE"),
                power.get("DRAM"),
                baseline_data.get("duration_seconds"),
                baseline_data.get("sample_count"),
                std_dev.get("PACKAGE"),
                std_dev.get("CORE", std_dev.get("CPU_P")),
                std_dev.get("UNCORE"),
                std_dev.get("DRAM"),
                metadata.get("governor"),
                metadata.get("turbo"),
                metadata.get("background_cpu"),
                metadata.get("processes"),
                baseline_data.get("method", "idle_measurement"),
                power.get("GPU"),
                std_dev.get("GPU"),
                gpu_method,
                std_dev_json,
            ),
        )
        self._insert_baseline_domains(baseline_id, power, std_dev)
        return baseline_id

    def _insert_baseline_domains(self, baseline_id, power_watts, std_dev_watts):
        # type: (str, dict, dict) -> None
        """Insert one row per canonical domain into idle_baseline_domains (BDC-3)."""
        import logging as _log
        for canonical_name, power in power_watts.items():
            cur = self.conn.execute(
                "SELECT domain_id FROM energy_domains WHERE name = ?",
                (canonical_name,),
            )
            row = cur.fetchone()
            if row is None:
                _log.getLogger(__name__).warning(
                    "_insert_baseline_domains: '%s' not in energy_domains",
                    canonical_name,
                )
                continue
            self.conn.execute(
                "INSERT OR IGNORE INTO idle_baseline_domains "
                "(baseline_id, domain_id, power_watts, std_watts) VALUES (?,?,?,?)",
                (baseline_id, row[0], power, std_dev_watts.get(canonical_name, 0.0)),
            )

    def insert_run(self, run_data: Dict[str, Any]) -> int:
        """
        Insert a single run with all its metrics.

        This is a simplified version - the full 80-column insert
        will be implemented in the repositories split.
        """
        # This is a placeholder - full implementation will be in repositories/runs.py
        raise NotImplementedError("Full run insertion will be in repositories/runs.py")

    def insert_orchestration_events(
        self, run_id: int, events: List[Dict[str, Any]]
    ) -> None:
        """Insert orchestration events for a run."""
        if not events:
            return

        # No transaction wrapper - caller manages transactions
        for ev in events:
            self.conn.execute(
                """
                INSERT INTO orchestration_events
                (run_id, attempt_id, step_index, phase, event_type,
                 start_time_ns, end_time_ns,
                 duration_ns, power_watts, cpu_util_percent, interrupt_rate,
                 event_energy_uj, tax_contribution_uj, tax_percent,
                 tool_name, io_bytes_read, io_bytes_written,
                 input_payload_hash, output_payload_hash,
                 tool_success, tool_result_rows,
                 tool_cpu_time_ns, tool_memory_delta_kb, tool_args_json, tool_result_json, fixture_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    run_id,
                    # Bug 7 fix: attempt_id from event dict, NULL for legacy events.
                    ev.get("attempt_id"),
                    ev.get("step_index"),
                    ev.get("phase"),
                    ev.get("event_type"),
                    ev.get("start_time_ns"),
                    ev.get("end_time_ns"),
                    ev.get("duration_ns"),
                    ev.get("power_watts"),
                    ev.get("cpu_util_percent"),
                    ev.get("interrupt_rate"),
                    ev.get("event_energy_uj"),
                    ev.get("tax_contribution_uj"),
                    ev.get("tax_percent"),
                    ev.get("metadata", {}).get("tool_name"),
                    ev.get("metadata", {}).get("io_bytes_read"),
                    ev.get("metadata", {}).get("io_bytes_written"),
                    ev.get("metadata", {}).get("input_payload_hash"),
                    ev.get("metadata", {}).get("output_payload_hash"),
                    (None if ev.get("metadata", {}).get("success") is None else int(ev.get("metadata", {}).get("success"))),
                    ev.get("metadata", {}).get("result_rows"),
                    ev.get("metadata", {}).get("cpu_time_ns"),
                    ev.get("metadata", {}).get("memory_delta_kb"),
                    ev.get("metadata", {}).get("tool_args_json"),    # 46.18b: verifier input
                    ev.get("metadata", {}).get("tool_result_json"),
                    ev.get("metadata", {}).get("fixture_version"),
                ),
            )

    def insert_energy_samples(self, run_id: int, samples: List[Dict[str, Any]]) -> None:
        """Insert high-frequency RAPL samples."""
        if not samples:
            return

        # No transaction wrapper - caller manages transactions
        for s in samples:
            self.conn.execute(
                """
                INSERT INTO energy_samples
                (run_id, timestamp_ns, pkg_energy_uj, core_energy_uj, uncore_energy_uj, dram_energy_uj)
                VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    run_id,
                    s.get("timestamp_ns"),
                    s.get("pkg_energy_uj"),
                    s.get("core_energy_uj"),
                    s.get("uncore_energy_uj"),
                    s.get("dram_energy_uj"),
                ),
            )

    def insert_spans(self, run_id: int, span_records: list) -> None:
        """Insert span tree rows accumulated by SpanWriter for one run."""
        if not span_records:
            return
        # Caller manages transaction — no wrapper here, same as all insert_* methods.
        for r in span_records:
            self.conn.execute(
                """
                INSERT OR IGNORE INTO spans
                    (span_id, trace_id, parent_span_id, run_id,
                     vocabulary, vocabulary_version, kind, name,
                     start_ns, end_ns, start_wall, status,
                     tenant_kind, tenant_ref)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    r["span_id"], r["trace_id"], r.get("parent_span_id"), run_id,
                    r.get("vocabulary", "agent"), r.get("vocabulary_version", "1"),
                    r["kind"], r["name"],
                    r["start_ns"], r.get("end_ns"), r.get("start_wall"), r.get("status", "closed"),
                    r.get("tenant_kind"), r.get("tenant_ref"),
                ),
            )
            for p in r.get("placements", []):
                self.conn.execute(
                    """
                    INSERT INTO span_placements
                        (span_id, node, device, phase, start_ns, end_ns)
                    VALUES (?,?,?,?,?,?)
                    """,
                    (r["span_id"], p["node"], p["device"],
                     p.get("phase"), p["start_ns"], p.get("end_ns")),
                )
            for key, val in r.get("attributes", {}).items():
                from core.vocabularies.agent.span_writer import _encode_attribute
                value_type, value_text = _encode_attribute(val)
                self.conn.execute(
                    """
                    INSERT OR REPLACE INTO span_attributes
                        (span_id, key, value_text, value_type)
                    VALUES (?,?,?,?)
                    """,
                    (r["span_id"], key, value_text, value_type),
                )
            for ev in r.get("events", []):

                from core.vocabularies.agent.span_writer import _encode_attribute
                import json
                attrs_json = json.dumps(ev.get("attributes") or {})
                self.conn.execute(
                    """
                    INSERT INTO span_events
                        (span_id, event_type, ts_ns, attributes)
                    VALUES (?,?,?,?)
                    """,
                    (r["span_id"], ev["event_type"], ev["ts_ns"], attrs_json),
                )

    def insert_span_annotations(self, annotations: list) -> None:
        """Insert span annotation rows. Caller manages transaction."""
        if not annotations:
            return
        for a in annotations:
            import json
            self.conn.execute(
                """
                INSERT INTO span_annotations
                    (span_id, annotation_type, annotation_version,
                     source, payload, provenance_ref)
                VALUES (?,?,?,?,?,?)
                """,
                (
                    a["span_id"],
                    a["annotation_type"],
                    a.get("annotation_version", "1"),
                    a["source"],
                    json.dumps(a["payload"]) if not isinstance(a["payload"], str) else a["payload"],
                    a.get("provenance_ref"),
                ),
            )

    def insert_cpu_samples(self, run_id: int, samples: List[Dict[str, Any]]) -> None:
        """Insert CPU samples from turbostat."""
        if not samples:
            return

        # No transaction wrapper - caller manages transactions
        for s in samples:
            self.conn.execute(
                """
                INSERT INTO cpu_samples
                (run_id, timestamp_ns, 
                 cpu_util_percent, cpu_busy_mhz, cpu_avg_mhz,
                 c1_residency, c2_residency, c3_residency, c6_residency, c7_residency,
                 pkg_c8_residency, pkg_c9_residency, pkg_c10_residency,
                 package_power, dram_power,
                 gpu_rc6,
                 package_temp, ipc,
                 extra_metrics_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    run_id,
                    s.get("timestamp_ns"),
                    s.get("cpu_util_percent"),
                    s.get("cpu_busy_mhz"),
                    s.get("cpu_avg_mhz"),
                    s.get("c1_residency"),
                    s.get("c2_residency"),
                    s.get("c3_residency"),
                    s.get("c6_residency"),
                    s.get("c7_residency"),
                    s.get("pkg_c8_residency"),
                    s.get("pkg_c9_residency"),
                    s.get("pkg_c10_residency"),
                    s.get("package_power"),
                    s.get("dram_power"),
                    s.get("gpu_rc6"),
                    s.get("package_temp"),
                    s.get("ipc"),
                    s.get("extra_metrics_json"),
                ),
            )

    def insert_interrupt_samples(
        self, run_id: int, samples: List[Dict[str, Any]]
    ) -> None:
        """Insert interrupt samples."""
        if not samples:
            return

        # No transaction wrapper - caller manages transactions
        for s in samples:
            self.conn.execute(
                """
                INSERT INTO interrupt_samples
                (run_id, timestamp_ns, interrupts_per_sec)
                VALUES (?, ?, ?)
            """,
                (run_id, s.get("timestamp_ns"), s.get("interrupts_per_sec")),
            )

    def create_tax_summaries(self, exp_id: int) -> None:
        """
        Create tax summary entries for all agentic runs in an experiment.
        """
        # Get all runs with their run_number and workflow_type
        runs_info = self.execute(
            """
            SELECT r.run_id, r.run_number, e.workflow_type
            FROM runs r
            JOIN experiments e ON r.exp_id = e.exp_id
            WHERE r.exp_id = ?
        """,
            (exp_id,),
        )

        # Build mapping: run_number -> {linear: run_id, agentic: run_id}
        pairs = {}
        for r in runs_info:
            num = r["run_number"]
            if num not in pairs:
                pairs[num] = {}
            pairs[num][r["workflow_type"]] = r["run_id"]

        # For each pair that has both linear and agentic, compute tax
        # No transaction wrapper - caller manages transactions
        for num, pair in pairs.items():
            linear_id = pair.get("linear")
            agentic_id = pair.get("agentic")
            if linear_id and agentic_id:
                # Get dynamic energies
                energies = self.execute(
                    "SELECT run_id, dynamic_energy_uj FROM runs WHERE run_id IN (?, ?)",
                    (linear_id, agentic_id),
                )
                energy_dict = {e["run_id"]: e["dynamic_energy_uj"] for e in energies}

                linear_uj = energy_dict.get(linear_id, 0)
                agentic_uj = energy_dict.get(agentic_id, 0)
                tax_uj = agentic_uj - linear_uj
                tax_percent = (tax_uj / agentic_uj * 100) if agentic_uj > 0 else 0

                self.conn.execute(
                    """
                    INSERT INTO orchestration_tax_summary
                    (linear_run_id, agentic_run_id, linear_dynamic_uj, agentic_dynamic_uj,
                     orchestration_tax_uj, tax_percent)
                    VALUES (?, ?, ?, ?, ?, ?)
                """,
                    (linear_id, agentic_id, linear_uj, agentic_uj, tax_uj, tax_percent),
                )

    def insert_llm_interaction(self, interaction_data: dict) -> int:
        """Insert an LLM interaction record with all research metrics."""
        cursor = self.conn.execute(
            """
            INSERT INTO llm_interactions (
                run_id, step_index, workflow_type,
                prompt, response,
                model_name, provider,
                prompt_tokens, completion_tokens, total_tokens,
                api_latency_ms, compute_time_ms,
                app_throughput_kbps,
                total_time_ms,ttft_ms, tpot_ms, token_throughput, streaming_enabled,
                first_token_time_ns, last_token_time_ns, request_start_ns, prefill_energy_uj, preprocess_ms, non_local_ms, local_compute_ms, postprocess_ms,
                cpu_percent_during_wait,
                bytes_sent_approx, bytes_recv_approx, tcp_retransmits,
                    error_message, status, ttft_null_reason,
                    prompt_cached_tokens, prompt_eval_tokens, prompt_eval_ms, decode_ms, decode_tok_s, engine_timings_json, engine_request_id, engine_timing_source, engine_timing_null_reason, engine_timing_version, finish_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                interaction_data.get("run_id"),
                interaction_data.get("step_index"),
                interaction_data.get("workflow_type"),
                interaction_data.get("prompt"),
                interaction_data.get("response"),
                interaction_data.get("model_name"),
                interaction_data.get("provider"),
                interaction_data.get("prompt_tokens", 0),
                interaction_data.get("completion_tokens", 0),
                interaction_data.get("total_tokens", 0),
                interaction_data.get("api_latency_ms", 0),
                interaction_data.get("compute_time_ms", 0),
                interaction_data.get("app_throughput_kbps", 0),
                interaction_data.get("total_time_ms", 0),
                # Chunk 4 streaming fields — None for non-streaming adapters
                interaction_data.get('ttft_ms'),
                interaction_data.get('tpot_ms'),
                interaction_data.get('token_throughput'),
                interaction_data.get('streaming_enabled', 0),
                interaction_data.get('first_token_time_ns'),
                interaction_data.get('last_token_time_ns'),
                interaction_data.get('request_start_ns'),                
                interaction_data.get('prefill_energy_uj'),                
                interaction_data.get("preprocess_ms", 0),
                interaction_data.get("non_local_ms", 0),
                interaction_data.get("local_compute_ms", 0),
                interaction_data.get("postprocess_ms", 0),
                interaction_data.get("cpu_percent_during_wait", 0),
                interaction_data.get("bytes_sent_approx", 0),
                interaction_data.get("bytes_recv_approx", 0),
                interaction_data.get("tcp_retransmits"),
                interaction_data.get("error_message", ""),
                interaction_data.get("status", "success"),
                # Failed call with no ttft gets call_failed; success rows carry the adapter reason
                interaction_data.get("ttft_null_reason") or (
                    "call_failed" if interaction_data.get("status", "success") != "success"
                    and interaction_data.get("ttft_ms") is None else None),
                    interaction_data.get("prompt_cached_tokens"),
                    interaction_data.get("prompt_eval_tokens"),
                    interaction_data.get("prompt_eval_ms"),
                    interaction_data.get("decode_ms"),
                    interaction_data.get("decode_tok_s"),
                    interaction_data.get("engine_timings_json"),
                    interaction_data.get("engine_request_id"),
                    # a path that did not collect engine timing still states why (MIC-1)
                    interaction_data.get("engine_timing_source") or "unavailable",
                    (interaction_data.get("engine_timing_null_reason") if interaction_data.get("engine_timing_source")
                     else "not_collected_on_this_path"),
                    interaction_data.get("engine_timing_version"),
                    interaction_data.get("finish_reason"),   # v149
            ),
        )
        return cursor.lastrowid

    # ========================================================================
    # 6. QUERY METHODS
    # ========================================================================

    def get_run(self, run_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve a single run by ID."""
        result = self.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        return result[0] if result else None

    def get_runs_by_experiment(self, exp_id: int) -> List[Dict[str, Any]]:
        """Retrieve all runs for an experiment."""
        if not self.conn:
            self.connect()  # Auto-reconnect if needed
        return self.execute(
            "SELECT * FROM runs WHERE exp_id = ? ORDER BY run_number", (exp_id,)
        )

    def get_tax_summaries(self, exp_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Retrieve tax summaries, optionally filtered by experiment."""
        if exp_id is None:
            return self.execute("SELECT * FROM orchestration_tax_summary")

        return self.execute(
            """
            SELECT ots.* FROM orchestration_tax_summary ots
            JOIN runs r ON ots.linear_run_id = r.run_id
            WHERE r.exp_id = ?
        """,
            (exp_id,),
        )

    def get_ml_data(self, workflow: Optional[str] = None) -> List[Dict[str, Any]]:
        """Retrieve flattened ML data from the ml_features view."""
        if workflow:
            return self.execute(
                "SELECT * FROM ml_features WHERE workflow_type = ?", (workflow,)
            )
        return self.execute("SELECT * FROM ml_features")
