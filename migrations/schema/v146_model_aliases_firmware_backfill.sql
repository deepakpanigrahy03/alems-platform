-- v146: canonical model ids (B10) and a backfill marker on firmware_config (B11). SPEC 46.18e.
CREATE TABLE IF NOT EXISTS model_aliases (
    alias               TEXT NOT NULL,          -- model name as stored in llm_interactions.model_name
    provider            TEXT NOT NULL,          -- llm_interactions.provider
    canonical_model_id  TEXT NOT NULL,          -- Hugging Face style id of the underlying weights
    quantization        TEXT,                   -- fp16, fp8, gguf q4 ...; NULL when the provider does not say
    source              TEXT NOT NULL,          -- how the mapping was decided
    PRIMARY KEY (alias, provider)
);
ALTER TABLE firmware_config ADD COLUMN backfilled INTEGER NOT NULL DEFAULT 0 CHECK (backfilled IN (0, 1));

INSERT INTO schema_version (version, applied_at, description)
VALUES (146, datetime('now'), 'model_aliases (canonical model ids); firmware_config.backfilled');
