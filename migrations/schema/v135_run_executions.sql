-- migrations/schema/v135_run_executions.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1).
-- Durable record of every physical goal execution run by the run loop, and of
-- every continuous-recording session attempt, so a campaign can resume after a
-- crash without running a goal twice or skipping one, and analysis can tell
-- accepted results from validity reruns and interrupted sessions from complete
-- ones. campaign_id is the experiments.group_id of the campaign's experiment
-- rows (plain column, no foreign key: group_id is not a key). goal_id links to
-- goal_execution once the goal row exists. Written outside measurement windows:
-- claimed before dispatch, saved and decided after the goal ends.
-- Growth: one row per goal execution plus one per session attempt; nothing is
-- deleted by code. Matching CREATE in core/database/schema.py (SC-2).

CREATE TABLE IF NOT EXISTS run_executions (
    execution_key       TEXT    PRIMARY KEY,   -- campaign | session attempt | logical goal | rerun index
    row_type            TEXT    NOT NULL CHECK (row_type IN ('goal', 'session')),
    campaign_id         TEXT    NOT NULL,      -- = experiments.group_id
    session_attempt_id  TEXT,                  -- NULL without continuous recording
    session_index       INTEGER,               -- 1, 2, 3 ... (session_goals planned goals each)
    logical_goal_id     TEXT    NOT NULL,      -- item id plus position in its block; 'session' for session rows
    rerun_index         INTEGER NOT NULL DEFAULT 0,   -- validity reruns: 0, 1
    state               TEXT    NOT NULL CHECK (state IN (
                            'claimed', 'saved', 'decided', 'interrupted_unknown', 'open', 'closed')),
    goal_id             INTEGER REFERENCES goal_execution(goal_id),   -- set when saved
    decision            TEXT    CHECK (decision IS NULL OR decision IN ('accept', 'rerun', 'stop')),
    validity_json       TEXT,
    kind                TEXT,                  -- profile | plan | schedule | NULL (file without kind)
    file_sha256         TEXT    NOT NULL,      -- a resume with a changed file is refused
    settings_json       TEXT    NOT NULL,      -- resolved run settings with sources, frozen per campaign
    claimed_utc_ns      INTEGER NOT NULL,
    saved_utc_ns        INTEGER,
    decided_utc_ns      INTEGER                -- for session rows: when the recording closed
);
CREATE INDEX IF NOT EXISTS idx_run_executions_campaign ON run_executions(campaign_id, logical_goal_id);
CREATE INDEX IF NOT EXISTS idx_run_executions_goal ON run_executions(goal_id);
