# Reserved migration numbers (MSC-7)

One line per number, added and pushed to main before the migration file is written.
Merge in number order. Never reuse a number, even if the migration is dropped (mark it dropped).

| Number | File | Owner | Date | State |
|---|---|---|---|---|
| v135 | v135_run_executions.sql | chunk 46 | 2026-11-29 | written, waiting for merge |
| v136 | v136_energy_domain_roles_and_ticks.sql | chunk 45 energy audit | 2026-11-29 | reserved |
| s025 | s025_energy_domain_roles.sql | chunk 45 energy audit | 2026-11-29 | reserved |
| v137 | v137_run_energy_parts.sql | chunk 45 energy audit | 2026-11-29 | reserved |
| s026 | s026_energy_domain_meanings.sql | chunk 45 | 2026-11-30 | reserved |
| v138 | v138_task_energy_fields.sql | chunk 45 | 2026-11-30 | reserved |
| v139 | v139_goal_success_assessed.sql | chunk 45 | 2026-12-04 | reserved |
| s027 | s027_goal_success_backfill.sql | chunk 45 | 2026-12-04 | reserved |
| v140 | v140_llm_timings_gpu_process.sql | chunk 45 llama.cpp timings, GPU processes | 2026-12-05 | reserved |
| v141 | v141_rescore_judgments.sql | chunk 45 rescore judge verdicts | 2026-12-05 | reserved |
| v142 | v142_campaign_runs_events.sql | campaign runner: campaign_runs, campaign_events | 2026-12-08 | reserved |
