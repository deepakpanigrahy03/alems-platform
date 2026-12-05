-- =============================================================================
-- migrations/schema/v139_goal_success_assessed.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1). Reserved in RESERVED.md (MSC-7).
-- Matching columns in core/database/schema.py CREATE_GOAL_EXECUTION (SC-1, SC-2) and
-- sqlite_adapter.py _col_additions (MSC-5).
--
-- Success is a judgment under a declared criterion (core/execution/success_assessment.py).
-- goal_execution.success keeps its stored meaning, the goal completed (a winning run), under
-- its historical name; it is not rebuilt (9 tables hold foreign keys to goal_execution and the
-- migration tool runs with foreign_keys=ON). New, nullable:
--   success_assessed     1 met the criterion, 0 did not, NULL not assessed (never 0 for unknown)
--   success_criterion    completed | pass_fail | score>=X
--   success_assessed_by  runtime | rescore:<version>
ALTER TABLE goal_execution ADD COLUMN success_assessed INTEGER CHECK(success_assessed IS NULL OR success_assessed IN (0, 1));
ALTER TABLE goal_execution ADD COLUMN success_criterion TEXT;
ALTER TABLE goal_execution ADD COLUMN success_assessed_by TEXT;
