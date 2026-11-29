-- =============================================================================
-- migrations/schema/v134_run_boundary_reads.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1). Matching CREATE in
-- core/database/schema.py (SC-2). Core table: every cumulative energy counter read at the four run
-- boundaries (before, t0, t1, after), so each window's energy is checked from its
-- own two reads on every meter of the machine (method boundary_counter_reads_v1).
-- Written at persistence on every execution path when the table exists.
-- =============================================================================

CREATE TABLE IF NOT EXISTS run_boundary_reads (
    run_id        INTEGER NOT NULL REFERENCES runs(run_id),
    mark          TEXT    NOT NULL CHECK(mark IN ('before', 't0', 't1', 'after')),
    source        TEXT    NOT NULL CHECK(source IN ('energy_reader', 'gpu_counter')),
    native_key    TEXT    NOT NULL,
    domain_id     INTEGER,
    value_uj      INTEGER NOT NULL,
    mark_wall_ns  INTEGER,
    method_id     TEXT    NOT NULL DEFAULT 'boundary_counter_reads_v1',
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, mark, source, native_key)
);
CREATE INDEX IF NOT EXISTS idx_run_boundary_reads_run ON run_boundary_reads(run_id);
