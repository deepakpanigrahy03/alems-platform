-- v140: engine timings per LLM call and the processes holding the GPU (chunk 45, 2026-12-05).
-- llm_interactions: engine neutral names; llama-server fills them from its per response timings
-- (cache_n, prompt_n, prompt_ms, predicted_ms, predicted_per_second); other engines may later.
ALTER TABLE llm_interactions ADD COLUMN prompt_cached_tokens INTEGER CHECK(prompt_cached_tokens IS NULL OR prompt_cached_tokens >= 0);
ALTER TABLE llm_interactions ADD COLUMN prompt_eval_tokens INTEGER CHECK(prompt_eval_tokens IS NULL OR prompt_eval_tokens >= 0);
ALTER TABLE llm_interactions ADD COLUMN prompt_eval_ms REAL CHECK(prompt_eval_ms IS NULL OR prompt_eval_ms >= 0);
ALTER TABLE llm_interactions ADD COLUMN decode_ms REAL CHECK(decode_ms IS NULL OR decode_ms >= 0);
ALTER TABLE llm_interactions ADD COLUMN decode_tok_s REAL CHECK(decode_tok_s IS NULL OR decode_tok_s >= 0);
ALTER TABLE llm_interactions ADD COLUMN engine_timings_json TEXT;
-- gpu_process_samples: which processes held the GPU, sampled with gpu_samples (filled by installer B).
CREATE TABLE IF NOT EXISTS gpu_process_samples (
    sample_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER NOT NULL REFERENCES runs(run_id),
    timestamp_ns  INTEGER NOT NULL,
    gpu_index     INTEGER NOT NULL DEFAULT 0,
    pid           INTEGER NOT NULL,
    process_name  TEXT,
    used_mem_mb   REAL CHECK(used_mem_mb IS NULL OR used_mem_mb >= 0),
    kind          TEXT CHECK(kind IS NULL OR kind IN ('compute', 'graphics')),
    source        TEXT
);
CREATE INDEX IF NOT EXISTS idx_gps_run ON gpu_process_samples(run_id);
