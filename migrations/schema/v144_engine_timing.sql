-- v144: engine phase timing per request (queue, prefill, decode). SPEC 46.17.
-- llm_interactions gains the engine side request id, phase boundaries on the recorder clock,
-- source, null reason and semantics version. prompt_eval_ms and decode_ms (v140) are reused for
-- the elapsed prefill and decode durations. Missing values stay NULL with a reason (MIC-1).
-- engine_phase_spans holds one row per measured interval; a request can have several.
ALTER TABLE llm_interactions ADD COLUMN engine_request_id TEXT;
ALTER TABLE llm_interactions ADD COLUMN engine_queue_ms REAL CHECK(engine_queue_ms IS NULL OR engine_queue_ms >= 0);
ALTER TABLE llm_interactions ADD COLUMN engine_arrival_ns INTEGER;
ALTER TABLE llm_interactions ADD COLUMN engine_first_scheduled_ns INTEGER;
ALTER TABLE llm_interactions ADD COLUMN engine_first_token_ns INTEGER;
ALTER TABLE llm_interactions ADD COLUMN engine_last_token_ns INTEGER;
ALTER TABLE llm_interactions ADD COLUMN engine_prefill_active_ms REAL CHECK(engine_prefill_active_ms IS NULL OR engine_prefill_active_ms >= 0);
ALTER TABLE llm_interactions ADD COLUMN engine_decode_active_ms REAL CHECK(engine_decode_active_ms IS NULL OR engine_decode_active_ms >= 0);
ALTER TABLE llm_interactions ADD COLUMN engine_preemption_count INTEGER CHECK(engine_preemption_count IS NULL OR engine_preemption_count >= 0);
ALTER TABLE llm_interactions ADD COLUMN engine_clock_uncertainty_ns INTEGER CHECK(engine_clock_uncertainty_ns IS NULL OR engine_clock_uncertainty_ns >= 0);
ALTER TABLE llm_interactions ADD COLUMN engine_timing_source TEXT CHECK(engine_timing_source IS NULL OR engine_timing_source IN ('otel','metrics','response','log','pending','unavailable'));
ALTER TABLE llm_interactions ADD COLUMN engine_timing_null_reason TEXT;
ALTER TABLE llm_interactions ADD COLUMN engine_timing_version TEXT;
CREATE INDEX IF NOT EXISTS idx_llm_engine_request ON llm_interactions(engine_request_id);

CREATE TABLE IF NOT EXISTS engine_phase_spans (
    phase_span_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    interaction_id     INTEGER NOT NULL REFERENCES llm_interactions(interaction_id),
    run_id             INTEGER NOT NULL REFERENCES runs(run_id),
    engine_request_id  TEXT NOT NULL,
    phase              TEXT NOT NULL CHECK(phase IN ('queue','prefill','decode','preempted')),
    start_ns           INTEGER NOT NULL,
    end_ns             INTEGER NOT NULL CHECK(end_ns >= start_ns),
    active_compute_ns  INTEGER CHECK(active_compute_ns IS NULL OR active_compute_ns >= 0),
    source             TEXT NOT NULL,
    timing_version     TEXT NOT NULL,
    created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_eps_run ON engine_phase_spans(run_id);
CREATE INDEX IF NOT EXISTS idx_eps_interaction ON engine_phase_spans(interaction_id);

INSERT INTO schema_version (version, applied_at, description)
VALUES (144, datetime('now'), 'Engine phase timing per request: llm_interactions engine_* columns, engine_phase_spans');
