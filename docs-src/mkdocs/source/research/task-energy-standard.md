# Task Energy Standard

---
**Method ID:** task_energy_v1
**Schema version:** 138 (runs.wall_*, goal_attempt and goal_execution task_energy_* and wall_*)
**Platforms verified:** NVIDIA Grace GB10 (aarch64)
**Status:** REVIEW
**Last updated:** 2026-11-30
---

## Overview { #task-energy-v1-overview }

A task's energy is everything the machine does because the task ran: the agent's CPU work, the model
server's CPU work, the GPU, memory, interconnect and the rest of the SoC. A-LEMS reports it at two fixed
boundaries over the task window [t0, t1):

| Name | Definition |
|---|---|
| Task energy, SoC (primary) | package counter at t1 minus package counter at t0 (gross) |
| Task energy, wall | the wall meter (GB10: DC_INPUT) readings summed over the task window |
| Marginal task energy | gross minus idle; idle = max(0, mean − 2σ) of the run's idle baseline × window |
| CPU, GPU, rest of SoC | the package split into its metered parts; rest of SoC = package − every part |
| Agent overhead | this process's share of CPU dynamic energy by busy CPU time (attribution v4); a part of CPU |
| Goal energy | sum over the goal's distinct runs; the winning attempt is successful energy, the rest overhead |

GPU only or CPU only is never called task energy. Every reported number names its boundary (SoC or wall),
gross or marginal, the baseline used for marginal values, and the unit (per task, per output token, per
successful task).

## Why a standard of its own { #task-energy-v1-rationale }

Existing practices each answer a narrower question. GPU energy per response omits the CPU and the rest of
the SoC (35 % of the task's marginal energy on a GB10 agentic run). Wall power per query cannot say where
the energy went. ISO/IEC 21031 leaves the boundary to the user, so two reports of the same task differ.
Process attribution by CPU time misses the model server and the GPU. This standard keeps each of these as a
named component and answers "what did this task cost".

## Platform Coverage { #task-energy-v1-platform-coverage }

| Platform | SoC boundary | Wall boundary | Parts |
|---|---|---|---|
| NVIDIA GB10 (SPBM) | PACKAGE | DC_INPUT | CPU_P + CPU_E, GPU, rest of SoC |
| x86 (RAPL) | PACKAGE | not measured (external meter) | CORE, UNCORE, DRAM where present |
| Apple silicon | UNIFIED | not measured | CPU_APPLE, GPU_APPLE |

Boundaries come from `config/energy_standard.yaml`; meters and their roles from `energy_domains`.

## Schema { #task-energy-v1-schema }

`runs.wall_energy_uj`, `wall_idle_uj`, `wall_dynamic_uj`, `wall_method`; `goal_attempt.task_energy_uj`,
`task_dynamic_uj`, `wall_energy_uj`, `wall_dynamic_uj`; `goal_execution.task_energy_uj`, `task_dynamic_uj`,
`task_energy_successful_uj`, `task_energy_overhead_uj`, `wall_energy_uj`, `wall_dynamic_uj` (migration v138).
Per part and window: `run_energy_parts` (energy_parts_v1). The older fields `goal_attempt.energy_uj` and
`goal_execution.total_energy_uj` keep their meaning: agent overhead (attributed CPU energy).

## Method Provenance { #task-energy-v1-provenance }

Written by `core/attribution/task_energy.py` in post run step 4c, after attribution and parts:
`compute_wall(run_id)` then `refresh_goal(goal_id)` for each goal of the run. `goal_execution_etl.process_one`
also refreshes, so every path (save_pair, save_single, execute_goal) carries the same values.

## Query Reference { #task-energy-v1-queries }

```sql
SELECT goal_id, task_energy_uj / 1e6 AS soc_J, task_dynamic_uj / 1e6 AS marginal_J,
       wall_energy_uj / 1e6 AS wall_J, task_energy_successful_uj / 1e6 AS successful_J,
       task_energy_overhead_uj / 1e6 AS overhead_J
FROM goal_execution;
```

## Verification { #task-energy-v1-verification }

`alems validate energy` checks the laws of `config/energy_laws.yaml` (W1, W2, G5 to G7 for this method; P1
to P7 for the parts). `alems show energy --goal N --html` shows the task's energy with every law verdict.

## Known Limitations { #task-energy-v1-limitations }

Marginal energy is only as good as its idle baseline: a baseline taken before a machine change (listed in
`config/machine_events.yaml`) is flagged. The model server's CPU share is inside "other processes" until the
server runs in its own cgroup. LLM window and orchestration energy per phase are not yet measured.
