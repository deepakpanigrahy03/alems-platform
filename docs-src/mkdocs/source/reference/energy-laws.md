# Energy Laws

Catalog `config/energy_laws.yaml` (energy_laws_v1.4), evaluated by `alems validate energy` and shown by
`alems show energy`. Each law is one read only SQL returning left and right values; a row holds within its
tolerance (absolute, percent, or per row such as two reading intervals × power at the task edges). Ids are
permanent: R run, P parts, W wall, T time, G attempt and goal. Runs whose stored values cannot be recomputed are
listed with the reason in `energy_exclusions.yaml` next to the store and reported as excluded.

## Commands

```
alems validate energy [--run N | --goal N | --since "YYYY-MM-DD HH:MM" | --last N] [--detail] [--law ID]
alems show energy [--goal N | --run N] [--html [PATH]] [--theme dark|white]
```

## Laws

| Id | Group | Rule | Scope | Meaning |
|---|---|---|---|---|
| R1 | run | package = idle + dynamic | run | Package splits into idle and dynamic |
| R2 | run | GPU = GPU idle + GPU dynamic | run | GPU splits into idle and dynamic |
| R3 | run | attributed = sum of phases | run | Phases make up the measured process |
| R4 | run | attribution table = run phases | run | Attribution table copies the run's phases |
| R5 | run | attributed ≤ dynamic | run | Measured process within dynamic |
| R6 | run | CPU split base = CPU dynamic | run | The CPU split shares the CPU meters' dynamic energy, not the package's (catches the old package split). The split sums readings, the part uses counters, so they may differ by up to one reading at each edge of the task (per row tolerance = 2 reading intervals x CPU power) |
| P1 | parts | package = sum of parts | run | Task parts add up to the package |
| P2 | parts | package dynamic = sum of part dynamics | run | Task dynamic parts add up to package dynamic |
| P3 | parts | task package part = run package | run | Package part of the task is the run's package energy |
| P4 | parts | pre package part = run pre task | run | Package part before the task is the run's pre task energy |
| P5 | parts | post package part = run post task | run | Package part after the task is the run's post task energy |
| P6 | parts | CPU_GPU rail ≈ CPU + GPU counters | run | The sampled CPU_GPU rail agrees with the CPU and GPU counters over the task (two independent meters); readings at the task edges may fall outside, so per row tolerance = 2 reading intervals x power |
| P7 | parts | SOC_PKG rail ≈ package counter | run | The sampled SOC_PKG rail agrees with the package counter over the task (two independent meters); per row tolerance = 2 reading intervals x power |
| W1 | wall | wall = wall idle + wall dynamic | run | Wall energy of the task splits into idle and dynamic (standard task_energy_v1) |
| W2 | wall | SoC ≤ wall | run | The SoC (package) energy of the task is at most the energy entering the machine |
| T1 | time | phase times ≤ task | run | Phase times inside the task |
| T2 | time | LLM latency ≤ task | run | LLM latency inside the task |
| G1 | goal | attempt energy = run attributed | attempt | Attempt energy is its run's |
| G2 | goal | attempt GPU = run GPU dynamic | attempt | Attempt GPU energy is its run's GPU dynamic (schema.py goal_attempt.gpu_energy_uj) |
| G3 | goal | goal energy = sum of attempts | goal | Goal energy is its attempts' |
| G4 | goal | goal GPU = sum of run GPU | goal | Goal GPU energy is its runs' |
| G5 | goal | attempt task energy = run SoC energy | attempt | Each attempt carries its run's task energy (package gross over the task window) |
| G6 | goal | goal task energy = sum of its runs | goal | A goal's task energy is the sum over its distinct runs |
| G7 | goal | goal task energy = successful + overhead | goal | A goal's task energy splits into the winning attempt and the failed attempts |
