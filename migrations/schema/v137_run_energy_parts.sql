-- =============================================================================
-- migrations/schema/v137_run_energy_parts.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1). Reserved in RESERVED.md (MSC-7).
-- Matching CREATE in core/database/schema.py (SC-2). Core table: the run's energy per part
-- (package, cpu, gpu, memory, other, rest of SoC) in the pre, task and post windows, from the
-- boundary counter reads (v134) and the run's own idle baseline (method energy_parts_v1).
-- Parts come from energy_domains.split_role (v136); soc_rest = package - measured parts.
-- Written by core/attribution/energy_parts.py in the run's post ETL, every execution path.
-- =============================================================================

CREATE TABLE IF NOT EXISTS run_energy_parts (
    run_id        INTEGER NOT NULL REFERENCES runs(run_id),
    window_name   TEXT    NOT NULL CHECK(window_name IN ('pre', 'task', 'post')),
    part          TEXT    NOT NULL CHECK(part IN ('package', 'cpu', 'gpu', 'memory', 'other', 'soc_rest')),
    gross_uj      INTEGER,          -- counter at window end - counter at window start, summed over meters
    idle_uj       INTEGER,          -- sum of max(0, mean - 2 sigma) x window length; NULL if a meter has no idle
    dynamic_uj    INTEGER,          -- gross - idle, signed; NULL when idle is NULL
    window_ns     INTEGER NOT NULL, -- window length from the mark wall stamps
    meters        TEXT,             -- energy_domains names used, joined by '+'
    method_id     TEXT    NOT NULL DEFAULT 'energy_parts_v1',
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, window_name, part)
);
CREATE INDEX IF NOT EXISTS idx_run_energy_parts_run ON run_energy_parts(run_id);
