-- =============================================================================
-- energy_validation / e008_create_cpu_mem_and_link_traffic.sql
-- Extension migration: CPU memory traffic and CPU to GPU link traffic,
-- per run reader record and samples
-- =============================================================================
--
-- Written at persistence on every execution path from the traffic reader
-- family (alems.readers.traffic), routed by the result's table_family.
-- First plugin: alems-plugin-memlink (readers cpu_mem and cpu_gpu_link).
--   cpu_mem:      cpu_mem_traffic_imc_v1 (MEASURED, memory controller PMU) or
--                 cpu_mem_traffic_pmu_v1 (INFERRED, core PMU x line size).
--   cpu_gpu_link: link_traffic_pcie_nvml_v1 (MEASURED, NVML byte counters) or
--                 link_traffic_pcie_rate_v1 (INFERRED, NVML rate x interval);
--                 a C2C link without a byte counter stores status 'unavailable'
--                 with the reason (inferred C2C payload: GPU memory traffic table).
-- method_id and fidelity are NULL when no source exists (no method applied).
-- Raw bytes per sample; missing values NULL, never 0 (MIC-1).
-- t_start_ns / t_end_ns: the reader's host monotonic clock.
--
-- Rule MSC-4: DDL only in this file.
-- =============================================================================

CREATE TABLE IF NOT EXISTS energy_validation_cpu_mem_traffic_runs (
    run_id            INTEGER NOT NULL REFERENCES runs(run_id),
    reader            TEXT    NOT NULL,
    method_id         TEXT,
    fidelity          TEXT    CHECK(fidelity IS NULL OR fidelity IN ('MEASURED', 'INFERRED', 'LIMITED')),
    status            TEXT    NOT NULL CHECK(status IN ('measured', 'unavailable', 'failed')),
    reason            TEXT,
    source            TEXT,
    interval_ms       INTEGER,
    sample_count      INTEGER NOT NULL CHECK(sample_count >= 0),
    config_json       TEXT,
    quality_json      TEXT,
    created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, reader)
);

CREATE TABLE IF NOT EXISTS energy_validation_cpu_mem_traffic_samples (
    sample_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id             INTEGER NOT NULL REFERENCES runs(run_id),
    reader             TEXT    NOT NULL,
    t_start_ns         INTEGER,
    t_end_ns           INTEGER,
    interval_ns        INTEGER,
    read_bytes         INTEGER,
    write_bytes        INTEGER,
    counts_json        TEXT,
    measurement_scope  TEXT    NOT NULL DEFAULT 'machine_wide',
    quality_flag       TEXT
);
CREATE INDEX IF NOT EXISTS idx_ev_cpu_mem_traffic_run ON energy_validation_cpu_mem_traffic_samples(run_id);

CREATE TABLE IF NOT EXISTS energy_validation_link_traffic_runs (
    run_id            INTEGER NOT NULL REFERENCES runs(run_id),
    reader            TEXT    NOT NULL,
    method_id         TEXT,
    fidelity          TEXT    CHECK(fidelity IS NULL OR fidelity IN ('MEASURED', 'INFERRED', 'LIMITED')),
    status            TEXT    NOT NULL CHECK(status IN ('measured', 'unavailable', 'failed')),
    reason            TEXT,
    source            TEXT,
    interval_ms       INTEGER,
    sample_count      INTEGER NOT NULL CHECK(sample_count >= 0),
    config_json       TEXT,
    quality_json      TEXT,
    created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, reader)
);

CREATE TABLE IF NOT EXISTS energy_validation_link_traffic_samples (
    sample_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id             INTEGER NOT NULL REFERENCES runs(run_id),
    reader             TEXT    NOT NULL,
    link               TEXT,
    t_start_ns         INTEGER,
    t_end_ns           INTEGER,
    interval_ns        INTEGER,
    tx_bytes           INTEGER,
    rx_bytes           INTEGER,
    quality_flag       TEXT
);
CREATE INDEX IF NOT EXISTS idx_ev_link_traffic_run ON energy_validation_link_traffic_samples(run_id);
