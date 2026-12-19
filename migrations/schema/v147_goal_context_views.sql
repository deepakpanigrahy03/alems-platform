-- v147: goal context (SPEC 46.18d). goal_attempt.lead_in_s (B6); views for guard rest windows (B9) and
-- inter goal windows (between goal energy joins these to the continuous recording when it is on).
ALTER TABLE goal_attempt ADD COLUMN lead_in_s REAL CHECK(lead_in_s IS NULL OR lead_in_s >= 0);
CREATE VIEW IF NOT EXISTS v_guard_rest_windows AS
SELECT e.episode_id, e.event_id, e.run_id, e.goal_id, e.utc_ns AS rest_start_utc_ns,
       (SELECT MIN(n.utc_ns) FROM safety_guard_events n WHERE n.episode_id = e.episode_id AND n.seq > e.seq) AS rest_end_utc_ns,
       json_extract(e.detail_json, '$.rest_s') AS rest_s,
       json_extract(e.detail_json, '$.requested_rest_s') AS requested_rest_s
FROM safety_guard_events e WHERE e.event_type = 'rest_wait';
CREATE VIEW IF NOT EXISTS v_inter_goal_windows AS
SELECT g.exp_id, g.previous_goal_id, g.goal_id,
       (SELECT MAX(a.finished_at_ns) FROM goal_attempt a WHERE a.goal_id = g.previous_goal_id) AS gap_start_ns,
       (SELECT MIN(a.started_at_ns) FROM goal_attempt a WHERE a.goal_id = g.goal_id) AS gap_end_ns,
       g.inter_goal_pause_s, g.pre_goal_idle_temp_c
FROM goal_execution g WHERE g.previous_goal_id IS NOT NULL;

INSERT INTO schema_version (version, applied_at, description)
VALUES (147, datetime('now'), 'goal_attempt.lead_in_s; views v_guard_rest_windows, v_inter_goal_windows');
