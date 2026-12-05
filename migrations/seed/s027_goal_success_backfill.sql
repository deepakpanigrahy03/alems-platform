-- =============================================================================
-- migrations/seed/s027_goal_success_backfill.sql
-- Data only (MSC-4). Immutable after first commit (MSC-1). Reserved in RESERVED.md (MSC-7).
-- Rows written before v139 hold success = completed: say so under the criterion that made them.
-- Rows already assessed (success_criterion set) are left as they are.
UPDATE goal_execution
   SET success_assessed = success, success_criterion = 'completed', success_assessed_by = 'runtime'
 WHERE success_criterion IS NULL;
