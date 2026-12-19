-- v148: run to guard episode view (SPEC 46.18c2, master Q3). The guard stores its settings per episode
-- (config_json, config_sha256); a run belongs to the episode whose time span holds the run start.
-- Integrity checks that every benchmark run maps to exactly one episode. No new table.
CREATE VIEW IF NOT EXISTS v_run_guard_config AS
SELECT r.run_id, e.episode_id, e.entry_path, e.policy_version, e.config_sha256, e.config_json,
       e.started_utc_ns, e.ended_utc_ns, e.status
FROM runs r JOIN safety_guard_episodes e
  ON r.start_time_ns >= e.started_utc_ns AND r.start_time_ns <= COALESCE(e.ended_utc_ns, 9223372036854775807);

INSERT INTO schema_version (version, applied_at, description)
VALUES (148, datetime('now'), 'view v_run_guard_config (run to guard episode)');
