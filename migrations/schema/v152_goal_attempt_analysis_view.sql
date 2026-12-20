-- v152 (46.18): single exclusion point for interrupted attempts.
-- v_goal_attempt = goal_attempt without aborted rows (abort_reason set).
-- Every analysis view reads it; writers and integrity checks read the table.
-- Separate from v151 so a fresh install (column already in schema.py, v151
-- recorded as applied without running) still gets these views.
DROP VIEW IF EXISTS v_goal_attempt;
CREATE VIEW v_goal_attempt AS SELECT * FROM goal_attempt WHERE abort_reason IS NULL;
DROP VIEW IF EXISTS v_failure_energy_taxonomy;
CREATE VIEW v_failure_energy_taxonomy AS
SELECT
    'reasoning'                 AS failure_domain,
    'hallucination'             AS failure_category,
    he.hallucination_type       AS failure_subtype,
    COUNT(*)                    AS event_count,
    SUM(he.wasted_energy_uj_real) / 1e6  AS total_wasted_j,
    AVG(he.wasted_energy_uj_real) / 1e6  AS avg_wasted_j,
    ge.workflow_type,
    EXISTS (
        SELECT 1 FROM v_goal_attempt ga2
        WHERE ga2.goal_id = he.goal_id
          AND ga2.attempt_number > ga.attempt_number
          AND ga2.outcome = 'success'
    )                           AS corrected_by_retry
FROM hallucination_events he
JOIN v_goal_attempt ga   ON he.attempt_id = ga.attempt_id
JOIN goal_execution ge ON he.goal_id = ge.goal_id
GROUP BY he.hallucination_type, ge.workflow_type

UNION ALL

SELECT
    'execution'                 AS failure_domain,
    'tool_failure'              AS failure_category,
    tfe.failure_type            AS failure_subtype,
    COUNT(*)                    AS event_count,
    SUM(tfe.wasted_energy_uj) / 1e6  AS total_wasted_j,
    AVG(tfe.wasted_energy_uj) / 1e6  AS avg_wasted_j,
    ge.workflow_type,
    0                           AS corrected_by_retry
FROM tool_failure_events tfe
JOIN v_goal_attempt ga   ON tfe.attempt_id = ga.attempt_id
JOIN goal_execution ge ON tfe.goal_id = ge.goal_id
GROUP BY tfe.failure_type, ge.workflow_type;
DROP VIEW IF EXISTS v_quality_energy_frontier;
CREATE VIEW v_quality_energy_frontier AS
SELECT
    oq.attempt_id,
    oq.goal_id,
    oq.normalized_score,
    oq.metric_type,
    oq.judge_method,
    oq.score_method,
    oq.judge_count,
    ge.total_energy_uj      / 1e6  AS total_goal_energy_j,
    ga.energy_uj            / 1e6  AS attempt_energy_j,
    ga.orchestration_uj     / 1e6  AS attempt_orchestration_j,
    ga.compute_uj           / 1e6  AS attempt_compute_j,
    ga.outcome,
    ge.workflow_type,
    ge.goal_type,
    ge.difficulty_level,
    CASE WHEN oq.normalized_score > 0
         THEN ge.total_energy_uj / oq.normalized_score
         ELSE NULL
    END                            AS energy_per_quality_point_uj,
    e.experiment_type
FROM output_quality oq
JOIN v_goal_attempt ga   ON oq.attempt_id = ga.attempt_id
JOIN goal_execution ge ON oq.goal_id = ge.goal_id
JOIN experiments e     ON ge.exp_id = e.exp_id
WHERE oq.score_method != 'needs_review'
  AND e.experiment_type IN (
      'normal','overhead_study','retry_study',
      'failure_injection','quality_sweep','ablation','pilot'
  );
DROP VIEW IF EXISTS v_wasted_energy_per_success;
CREATE VIEW v_wasted_energy_per_success AS
SELECT
    e.group_id                                          AS experiment_group,
    e.model_name,
    e.provider,
    SUM(CASE WHEN ga.is_winning = 0 THEN ga.energy_uj ELSE 0 END)
                                                        AS e_waste_uj,
    COUNT(DISTINCT CASE WHEN ge.success = 1
          THEN ge.goal_id END)                          AS n_success,
    CASE
        WHEN COUNT(DISTINCT CASE WHEN ge.success = 1
             THEN ge.goal_id END) > 0
        THEN SUM(CASE WHEN ga.is_winning = 0
                 THEN ga.energy_uj ELSE 0 END)
             * 1.0
             / COUNT(DISTINCT CASE WHEN ge.success = 1
               THEN ge.goal_id END)
        ELSE NULL
    END                                                 AS waste_per_success_uj,
    COUNT(DISTINCT ge.goal_id)                          AS total_goals,
    ROUND(
        COUNT(DISTINCT CASE WHEN ge.success = 1
              THEN ge.goal_id END) * 100.0
        / NULLIF(COUNT(DISTINCT ge.goal_id), 0),
    2)                                                  AS success_rate_pct,
    SUM(ga.energy_uj)                                   AS total_energy_uj,
    COUNT(ga.attempt_id)                                AS total_attempts
FROM experiments e
JOIN goal_execution ge ON ge.exp_id = e.exp_id
JOIN v_goal_attempt  ga  ON ga.goal_id = ge.goal_id
WHERE e.is_valid = 1
  AND e.experiment_type IN ('normal', 'retry_study', 'failure_injection')
GROUP BY e.group_id, e.model_name, e.provider;
DROP VIEW IF EXISTS v_runs_goal;
CREATE VIEW v_runs_goal AS
SELECT r.*,
       ga.goal_id,
       ga.attempt_id,
       ga.attempt_number,
       ga.outcome,
       ga.is_winning
FROM runs r
LEFT JOIN v_goal_attempt ga ON ga.run_id = r.run_id;
DROP VIEW IF EXISTS v_inter_goal_windows;
CREATE VIEW v_inter_goal_windows AS
SELECT g.exp_id, g.previous_goal_id, g.goal_id,
       (SELECT MAX(a.finished_at_ns) FROM v_goal_attempt a WHERE a.goal_id = g.previous_goal_id) AS gap_start_ns,
       (SELECT MIN(a.started_at_ns) FROM v_goal_attempt a WHERE a.goal_id = g.goal_id) AS gap_end_ns,
       g.inter_goal_pause_s, g.pre_goal_idle_temp_c
FROM goal_execution g WHERE g.previous_goal_id IS NOT NULL;
-- WCC-4 exception (46.18, approved): the 13 attempts left 'running' by
-- crashes in June and September 2026 are closed as cancelled, abort_reason crash.
-- The 3 pre-run failures (run_id -1, status failed) are real failures and are not touched.
UPDATE goal_attempt SET status = 'cancelled', abort_reason = 'crash',
       finished_at = COALESCE(finished_at, updated_at, started_at), updated_at = datetime('now')
WHERE status = 'running' AND attempt_id IN (219,762,805,859,860,862,863,2188,2189,2286,2287,2288,2606);
