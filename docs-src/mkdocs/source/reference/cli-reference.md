# CLI Reference

A-LEMS provides a single entry point for all operations: the `alems`
command. It is installed as a shell function in `~/.bashrc` during
`bash scripts/install.sh` and auto-discovers the project root by
walking up the directory tree.

---

## Developer Commands

### alems dev status

Show the current environment state.

```bash
alems dev status
```

Output:

```
  ┌─────────────────────────────────────────────────┐
  │  A-LEMS Environment Status                      │
  └─────────────────────────────────────────────────┘
  Platform:  nvidia_grace
  Env:       prod
  DB:        /mnt/alems-data/gn100-2b96/envs/prod/experiments.db
  Branch:    main
  Commit:    a1b2c3d
  Schema:    v086
  Python:    Python 3.12.3
```

### alems dev sync

Sync schema and configs without pulling from git. Runs migrations,
reloads YAML configs to DB, re-seeds methodology and quality config.

```bash
alems dev sync
```

### alems dev pull

Git pull followed by smart sync. Only runs migration and config reload
steps if the relevant files changed between old and new HEAD.

```bash
alems dev pull
```

### alems dev install

Run the full install script. Use for fresh installs or re-installs.

```bash
alems dev install
```

---

### alems dev install --no-sudo

Runs the installer without root; root steps are skipped and listed for an admin at
the end. See Installation.

### alems dev detect

```bash
alems dev detect
```

Reruns hardware detection, verification, thermal sensor discovery, environment, store
loading and GPU detection, without root. Ends with `energy_measurement`. Use after new
hardware, a new driver or a new hwmon module, then recreate older sandboxes.

### Doctor checks (alems dev sync, alems sandbox doctor)

Besides venv, data root, store, migrations and plugins, the doctor checks:

| Check | WARN when |
|---|---|
| shell function | an old `alems()` function is in `~/.bashrc` or `~/.zshrc` |
| data root agreement | `.alems-env` and `~/.alemsrc` name different data roots, or a path has a double slash |
| detection fresh | `hw_config.json` says modeled while a direct reader (SPBM, RAPL) exists |
| GPU energy | a GPU backend is present but gives no real energy reading (reason and fix shown) |

## Experiment Commands

### alems run

Run an experiment. Calls `run_experiment.py` with the given task ID
and any additional arguments.

```bash
alems run <task-id> [args]
```

Example:

```bash
alems run gsm8k_basic
```

Note: for full control over experiment parameters, call
`run_experiment.py` directly:

```bash
python3 core/execution/tests/run_experiment.py \
  --tasks gsm8k_basic \
  --repetitions 3 \
  --provider groq \
  --workflow-mode comparison \
  --experiment-type normal \
  --experiment-goal "your research question" \
  --save-db
```

### alems measure

Run an idle energy baseline measurement. Used after hardware changes
or when the baseline needs to be refreshed.

```bash
alems measure
```

### alems report

Generate an experiment report.

```bash
alems report
```

---

## run_experiment.py Arguments

| Argument | Default | Description |
|---|---|---|
| `--tasks` | required | Task ID or comma-separated list |
| `--provider` | `llama_cpp` | Provider name from models.yaml |
| `--providers` | none | Comma-separated providers for multi-provider runs |
| `--repetitions` / `-n` | 1 | Number of repetitions per task |
| `--cool-down` | 30 | Seconds between repetitions |
| `--workflow-mode` | `comparison` | `linear`, `agentic`, or `comparison` |
| `--experiment-type` | `normal` | Research intent label |
| `--experiment-goal` | none | Human readable research question |
| `--save-db` | false | Write results to database |
| `--verbose` | false | Print hardware counters per repetition |
| `--no-warmup` | false | Skip warmup run |
| `--list-tasks` | — | Print all available tasks and exit |
| `--config` | none | Path to experiment config YAML |

### --experiment-type values

| Type | Use |
|---|---|
| `normal` | Standard measurement run |
| `overhead_study` | Quantifying orchestration or framework overhead |
| `retry_study` | Studying retry behavior and energy cost |
| `failure_injection` | Controlled tool failure experiments |
| `quality_sweep` | Varying quality parameters |
| `calibration` | Baseline or hardware calibration |
| `ablation` | Ablation study |
| `pilot` | Exploratory run before full study |
| `debug` | Development — excluded from paper datasets |

---

## build-docs.sh Arguments

| Argument | Description |
|---|---|
| `--validate-only` | Run validator only, no diagram generation or build |
| `--serve` | Start mkdocs serve after build |
| `--strict` | Treat validator warnings as failures |

```bash
# Validate only — safe to run anytime
bash scripts/build-docs.sh --validate-only

# Full build
bash scripts/build-docs.sh

# Build and serve
bash scripts/build-docs.sh --serve
```

---

## alems_migrate.py Arguments

| Argument | Description |
|---|---|
| `--status` | Print migration history |
| `--check` | Validate manifest checksums |
| `--plan` | Dry run — show what would be applied |
| `--verify` | Checksum verification only |
| `--adopt` | One-time baseline adoption |

```bash
python3 scripts/tools/alems_migrate.py --status
python3 scripts/tools/alems_migrate.py --plan
```


## alems validate energy and alems show energy

See [Energy Laws](energy-laws.md).

```
alems validate energy [--run N | --goal N | --since T | --last N] [--detail] [--law ID] [--store PATH]
alems show energy [--goal N | --run N] [--html [PATH]] [--theme dark|white] [--store PATH]
```

## alems validate thermal and alems show thermal

```
alems validate thermal [--run N | --goal N | --session N | --since T | --last N] [--detail] [--no-accounting]
alems show thermal --goal N | --compare A B | --session N | --run N [--html [PATH]] [--export DIR] [--theme dark|white]
```

`--goal N` is the goal level (that goal only); `--compare A B` puts two goals side by side; `--session N` is the session level (every goal).
Laws, levels and baselines: [Thermal Laws](thermal-laws.md).
