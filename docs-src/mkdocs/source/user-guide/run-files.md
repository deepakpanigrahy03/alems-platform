# Run files: kinds, run settings and campaigns

---
**Status:** CURRENT
**Platforms verified:** NVIDIA Grace GB10 (aarch64)
**Last updated:** 2026-11-29
---

A run file is the YAML file you give to `alems run`. This page explains how a run file says what it
is, how it chooses whether temperature is recorded between goals, and how a long study resumes after
a crash without running a goal twice or skipping one.

## Kinds

A run file can declare its kind in its first two keys and in its name:

| Kind | File name | What it describes |
| --- | --- | --- |
| `profile` | `name.profile.yaml` | Tasks × providers × workflows × repetitions |
| `plan` | `name.plan.yaml` | A session plan (`session_plan` block): the plan chooses each step |
| `schedule` | `name.schedule.yaml` | A seeded study queue (`schedule` block) |

```yaml
kind: plan
kind_version: 1
tasks:
  - id: tg_single_calc
providers:
  - name: vllm_local
session_plan:
  plugin: fixed_pause
  params: {goals: 5, pause_s: 60}
```

A declared file is checked before anything runs. `alems run` stops with a message naming the file
when the kind is unknown, when the name disagrees with the kind (`x.plan.yaml` with `kind: profile`),
when the kind's block is missing (a plan without `session_plan`), or when another kind's block is
present. A file named `x.plan.yaml` without a `kind` line is refused as a mistake.

Files written before kinds (no `kind` line, plain `.yaml` name) keep working unchanged: they are run
exactly as before. Nothing needs converting.

## Run settings

Three settings say how a file is run, whatever its kind:

| Setting | Values | Meaning |
| --- | --- | --- |
| `recording` | `off`, `continuous` | `continuous` also records temperature, power and cooling between goals: an idle window before the first goal, every gap, and the cooling tail after the last goal |
| `gate` | `none`, `idle`, `thermal` | What the run waits for before each goal: nothing, an idle machine, or the safety guard's thermal admission |
| `session_goals` | whole number, default 50 | Planned goals per continuous recording, for long studies |

`recording: continuous` only observes. `gate` and session boundaries add waiting time, so they change
the timing of an experiment.

Set them in the file:

```yaml
run:
  recording: continuous
  gate: none
```

or for a whole sandbox in `config/run_settings.yaml` (the sandbox copy wins over the engine copy):

```yaml
run:
  recording: continuous
  gate: null          # null: the kind's default
  session_goals: 50
```

Which value wins, highest first: the file's `run` block, the older `recording.enabled` key, the
sandbox's `config/run_settings.yaml`, then the kind's default (`profile` and `plan`: recording off,
gate none; `schedule`: recording off, gate idle).

## Campaigns and resume

A scheduled profile runs as a campaign. The campaign id is stored in a small file next to the study's
ledger, so running the same command again resumes the same campaign; `--new-campaign` starts a fresh
one with the same file. Every experiment row of a campaign carries the campaign id as its `group_id`.

```bash
alems run my_study.schedule.yaml                  # starts, or resumes after a stop or crash
alems run my_study.schedule.yaml --new-campaign   # a fresh campaign
```

Every goal execution has a row in the store table `run_executions`: claimed before the goal starts,
saved when its goal row exists, decided after the validity check (`accept`, `rerun` or `stop`). After
a crash the same command reads these rows and:

- skips every goal already decided;
- continues a goal that needs a validity rerun at its next rerun index;
- measures again, under a new key, a goal that was saved but not yet decided (its result is kept, never counted);
- marks a goal that was claimed but never saved as `interrupted_unknown`;
- rebuilds any ledger line the crash lost, and drops a line cut in half.

Only one runner can work on a campaign at a time; a second one stops with a message. A resume with a
changed run file or changed run settings is refused: start a new campaign instead.

Each ledger line now also carries `campaign_id`, `execution_key`, `logical_goal_id` and `decision`.

## Query reference

**Progress of a campaign:** how many planned goals are decided, and how.

```sql
SELECT decision, COUNT(*) AS executions
FROM run_executions
WHERE campaign_id = :campaign AND row_type = 'goal'
GROUP BY decision;
```

**Accepted results only:** the goals that count, one per planned goal.

```sql
SELECT x.logical_goal_id, x.goal_id, g.success, g.total_energy_uj
FROM run_executions x
JOIN goal_execution g ON g.goal_id = x.goal_id
WHERE x.campaign_id = :campaign AND x.row_type = 'goal' AND x.decision = 'accept'
ORDER BY x.logical_goal_id;
```

**Crashes:** executions interrupted before they were saved.

```sql
SELECT execution_key, claimed_utc_ns
FROM run_executions
WHERE campaign_id = :campaign AND state = 'interrupted_unknown';
```

## Verification

```bash
alems run my_study.schedule.yaml --max-items 1   # one item, then stop
alems run my_study.schedule.yaml --max-items 1   # resumes: the first item is skipped
python scripts/test_exp_integrity.py --latest    # checks the run_executions rows of the campaign
```

## Known limitations

- **Campaigns for schedules only so far**: profiles and plans do not yet write `run_executions` rows.
  Workaround: none; they run as before.
- **Continuous recording for schedules**: refused for now; recording sessions (`session_goals`) arrive
  with the shared run loop.
  Workaround: run thermal plans with `alems thermal run`.
- **Crash during a goal**: a goal interrupted before it was saved may have run partly; it is measured
  again under a new key and the interrupted execution is kept, marked `interrupted_unknown`.
  Workaround: none needed; analysis uses accepted rows only.
