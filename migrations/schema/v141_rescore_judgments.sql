-- =============================================================================
-- migrations/schema/v141_rescore_judgments.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1). Reserved in RESERVED.md (MSC-7).
-- Matching CREATE_RESCORE_JUDGMENTS in core/database/schema.py (SC-1, SC-2), created in sqlite_adapter (SC-6).
-- One row per judge verdict on a goal (core/attribution/rescore_judge.py): primary verdicts also set the
-- goal's success; second judge verdicts only feed the agreement report. A verdict keeps its reason and raw
-- reply, so a retired hosted judge leaves its record. pass NULL means no verdict, with null_reason.
CREATE TABLE IF NOT EXISTS rescore_judgments (
    judgment_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id          INTEGER NOT NULL REFERENCES goal_execution(goal_id),
    judge_role       TEXT    NOT NULL CHECK(judge_role IN ('primary', 'second')),
    judge_model      TEXT    NOT NULL,
    judge_rev        TEXT,
    judge_family     TEXT    NOT NULL,
    answer_family    TEXT    NOT NULL,
    rubric_version   TEXT    NOT NULL,
    prompt_sha256    TEXT    NOT NULL,
    pass             INTEGER CHECK(pass IS NULL OR pass IN (0, 1)),
    score            REAL    CHECK(score IS NULL OR (score >= 0 AND score <= 1)),
    reason           TEXT,
    raw_json         TEXT,
    assessed_at_utc  INTEGER NOT NULL,
    assessed_by      TEXT    NOT NULL,
    null_reason      TEXT
);
CREATE INDEX IF NOT EXISTS idx_rj_goal ON rescore_judgments(goal_id, judge_role);
