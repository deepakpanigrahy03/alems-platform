---
**Status:** CURRENT
**Platforms verified:** nvidia_grace
**Last updated:** 2026-10-15
---

# Harness Extension Points

Scheduled profiles ([Scheduled Profiles](../user-guide/scheduled-profiles.md)) call three plugin types. Core loads each by entry point group and the name the profile gives; core never imports a plugin module directly.

| Group | Profile key | Called | Returns |
|---|---|---|---|
| `alems.harness.prepare` | `recovery.prepare` | once per goal, to build the pre attempt hook | a callable `hook(attempt_number) -> dict` |
| `alems.harness.deciders` | `recovery.arms.<arm>` | before every attempt from 2 on, through the hook | a policy string or `None` |
| `alems.harness.validity` | `validity.classifier` | after each goal | `{"codes": [...], "detail": {...}}` |

Registration in the plugin's `pyproject.toml`:

```toml
[project.entry-points."alems.harness.prepare"]
bfcl = "alems_plugin_bfcl.raf_hooks:make_prepare"

[project.entry-points."alems.harness.deciders"]
escalate_stub = "alems_plugin_bfcl.raf_hooks:escalate_stub"

[project.entry-points."alems.harness.validity"]
bfcl_raf = "alems_plugin_bfcl.raf_hooks:classify"
```

Entry points become visible after `pip install -e <plugin>` in the engine's environment.

## Window Rule

Every call on this page runs between attempts, never inside a measurement window [t0, t1]. `execute_goal` invokes the hook immediately before the harness starts an attempt. Work done here (cache resets, HTTP calls, state restore, decisions) is not measured as part of the attempt, and the attempt must not depend on timing set up here.

## Prepare

```python
def make_prepare(executor, base_url, policy, reset_path=None, decide=None):
    ...  # returns hook; core sets executor.pre_attempt_hook = hook
```

`policy` is the planned option (`B0`, `FR_cold`, ..., `RB_warm`). The hook records one dict per attempt on `executor._raf_prepare`; the scheduled runner copies it into the ledger and the validity classifier reads it. A hook never raises for a failed reset or restore; it adds a validity code instead.

The BFCL implementation (`alems_plugin_bfcl.prepare.PreAttempt`) does, per attempt: read the serving engine's cache statistics, reset the prefix cache when the policy requires it, call the decider (attempt 2 on), and restore tool state for FR, SR or RB with a check.

## Decider

```python
def decide(attempt_number: int, executor) -> Optional[str]: ...
```

Called before every attempt from 2 on. The executor carries the failure point, the provider state, the per attempt records and the context, which is everything a failure state needs. A returned policy replaces the current one for this and later attempts; `None` keeps it. Each decision is logged on `executor._raf_decisions` with its latency in ns. `escalate_stub` keeps the policy at attempt 2 and returns `FR_cold` at attempt 3; the R6 controller replaces it.

## Validity Classifier

```python
def classify(conn, goal_id, plan, prepare=None, attempt_meta=None) -> dict: ...
```

`conn` is a read connection. `plan` is the queue goal (task, class, phase, point, ordinal, policy, arm). Empty `codes` means valid; any code triggers the configured rerun. Codes that describe an outcome rather than a defect (for example `RB_NOT_APPLICABLE`) belong in `detail`, not in `codes`.

## Adapter Data Returned to execute_goal

A framework adapter may return, in its result's `execution` block, rows that `execute_goal` writes after the run row exists (real `run_id` and `attempt_id`, outside the window):

| Key | Written to |
|---|---|
| `pending_annotations` | `span_annotations`, linked to the attempt span |
| `pending_state_reuse` | `state_reuse_events` |

The meaning of the written rows is in [Recovery Data](recovery-data.md).


## Schedule builders

A scheduled profile's queue comes from a schedule builder: a plugin class registered under the
entry point group `alems.harness.schedules` that subclasses `alems_sdk.schedule.ScheduleBuilderABC`.
The engine runs every builder the same way (campaign records, resume, ledger, validity reruns,
safety guard); the builder only builds the queue and declares its default run values.

| Member | Meaning |
| --- | --- |
| `NAME` | entry point name; written to every ledger line as `schedule_builder` |
| `CONTRACT_VERSION` | must equal `alems_sdk.schedule.SCHEDULE_CONTRACT_VERSION`; a mismatch stops the run with a message |
| `DEFAULTS` | default run values for the keys in `DEFAULT_KEYS` (experiment type, workflow, quality, retry limit, country, prepare hook, validity classifier); the profile's `study` block overrides each; the resolved values are written to every ledger line as `resolved` |
| `build_queue(sched, families)` | seeded queue of items, each with `id`, `kind`, `position`, `goals`; the same input must give the same queue |
| `count_goals(queue)` | goal counts for the progress line |
| `parse_option(opt)` | `policy@arm` as `(policy, arm)`; `ARM_FIXED` when no arm is named |

The `recovery` builder also reads `schedule.attempts`: a study wide attempt budget given to every failure family without its own `attempts` (families that set theirs keep it; without it a family has 2 attempts, one retry). For EAR arms set it high enough (for example 4 or 5) so the decider has room to choose.

A profile chooses its builder with `schedule.builder: <name>`; a profile without one uses
`schedules.default_builder` from `config/run_settings.yaml` (the engine ships `recovery`, the
recovery study design in `alems-plugin-bfcl`). `alems_sdk.schedule.check_builder(cls)` and
`conformance_problems(builder, sched)` check a new builder against the contract (version, name,
defaults; same queue for the same input, unique item ids, required item fields).


## EAR decision core

The EAR recovery decision logic lives once, in `alems-plugin-ear` (Python package `alems_ear`,
installed in every environment by `alems dev install-plugins`). The `ear` and `token_rule` deciders
of `alems-plugin-bfcl` read the failure state from the live agent run (`decider/adapter.py`,
`decider/state.py`) and use the library's decision core: `decider/base.py`, `predict.py` and
`beta_p.py` re-export `alems_ear._vendor.base`, `predict` and `beta_p`. Change the decision logic
only in `alems-plugin-ear`; a test in `alems-plugin-bfcl` checks that both plugins share the same objects.
