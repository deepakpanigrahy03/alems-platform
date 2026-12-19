-- v145: verified scoring and per call tool record (SPEC 46.18b).
-- goal_attempt: four separate outcome fields plus verifier version and evidence; pass_fail stays (legacy).
-- orchestration_events: tool arguments and result (truncated JSON) and the fixture version that served the call.
-- runs and goal_execution: manifest and inter goal fields, filled by later writers (46.18d).
ALTER TABLE goal_attempt ADD COLUMN completed INTEGER CHECK(completed IS NULL OR completed IN (0, 1));
ALTER TABLE goal_attempt ADD COLUMN verified_correct INTEGER CHECK(verified_correct IS NULL OR verified_correct IN (0, 1));
ALTER TABLE goal_attempt ADD COLUMN infra_failure INTEGER CHECK(infra_failure IS NULL OR infra_failure IN (0, 1));
ALTER TABLE goal_attempt ADD COLUMN verifier_failure INTEGER CHECK(verifier_failure IS NULL OR verifier_failure IN (0, 1));
ALTER TABLE goal_attempt ADD COLUMN verifier_version TEXT;
ALTER TABLE goal_attempt ADD COLUMN verifier_evidence TEXT;
ALTER TABLE orchestration_events ADD COLUMN tool_args_json TEXT;
ALTER TABLE orchestration_events ADD COLUMN tool_result_json TEXT;
ALTER TABLE orchestration_events ADD COLUMN fixture_version TEXT;
ALTER TABLE runs ADD COLUMN tracing_mode TEXT;
ALTER TABLE runs ADD COLUMN engine_name TEXT;
ALTER TABLE runs ADD COLUMN engine_version TEXT;
ALTER TABLE runs ADD COLUMN model_revision TEXT;
ALTER TABLE runs ADD COLUMN model_precision TEXT;
ALTER TABLE runs ADD COLUMN serving_config_hash TEXT;
ALTER TABLE runs ADD COLUMN stub_snapshot_sha256 TEXT;
ALTER TABLE goal_execution ADD COLUMN previous_goal_id INTEGER;
ALTER TABLE goal_execution ADD COLUMN inter_goal_pause_s REAL CHECK(inter_goal_pause_s IS NULL OR inter_goal_pause_s >= 0);
ALTER TABLE goal_execution ADD COLUMN pre_goal_idle_temp_c REAL;

INSERT INTO schema_version (version, applied_at, description)
VALUES (145, datetime('now'), 'Verified scoring fields, tool args and results per call, run manifest and inter goal fields');
