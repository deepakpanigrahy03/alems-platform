-- v149: llm_interactions.finish_reason (SPEC 46.18c3c). The server's finish reason per call (stop, length,
-- tool_calls, ...); NULL when the server sent none (MIC-1). Before v149 the streaming path wrote no column and
-- its rebuilt reply always said "stop".
ALTER TABLE llm_interactions ADD COLUMN finish_reason TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (149, datetime('now'), 'llm_interactions.finish_reason');
