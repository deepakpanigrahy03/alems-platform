-- =============================================================================
-- migrations/schema/v138_task_energy_fields.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1). Reserved in RESERVED.md (MSC-7).
-- Matching columns in core/database/schema.py CREATE_RUNS, CREATE_GOAL_ATTEMPT, CREATE_GOAL_EXECUTION (SC-1, SC-2).
-- Matching entries in sqlite_adapter.py _col_additions (MSC-5): new code on a store whose migrations
-- have not run gets the columns at startup; the migration runner treats an existing column as applied.
--
-- Fields of the A-LEMS task energy standard task_energy_v1 (claude/STANDARD_task_energy_v1.md).
-- runs: wall energy over the task window, written by core/attribution/task_energy.py (ETL populated, NULL at insert, SC-4).
-- goal_attempt, goal_execution: task energy (SoC = package gross over the task window), its marginal (dynamic),
-- and wall energy, the goal adds successful (winning attempt) and overhead (failed attempts) task energy.
-- energy_uj and total_energy_uj keep their meaning (this process's attributed CPU energy, SC-5).
-- Author: Deepak Panigrahy. Date: 2026-11-30.
-- =============================================================================
ALTER TABLE runs ADD COLUMN wall_energy_uj INTEGER;
ALTER TABLE runs ADD COLUMN wall_idle_uj INTEGER;
ALTER TABLE runs ADD COLUMN wall_dynamic_uj INTEGER;
ALTER TABLE runs ADD COLUMN wall_method TEXT;
ALTER TABLE goal_attempt ADD COLUMN task_energy_uj INTEGER;
ALTER TABLE goal_attempt ADD COLUMN task_dynamic_uj INTEGER;
ALTER TABLE goal_attempt ADD COLUMN wall_energy_uj INTEGER;
ALTER TABLE goal_attempt ADD COLUMN wall_dynamic_uj INTEGER;
ALTER TABLE goal_execution ADD COLUMN task_energy_uj INTEGER;
ALTER TABLE goal_execution ADD COLUMN task_dynamic_uj INTEGER;
ALTER TABLE goal_execution ADD COLUMN task_energy_successful_uj INTEGER;
ALTER TABLE goal_execution ADD COLUMN task_energy_overhead_uj INTEGER;
ALTER TABLE goal_execution ADD COLUMN wall_energy_uj INTEGER;
ALTER TABLE goal_execution ADD COLUMN wall_dynamic_uj INTEGER;
