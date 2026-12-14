---
**Method ID:** none (scheduling only; no calculated value is stored)
**Schema version:** thermal_exposure e007 (te_session.pacing_params_json)
**Platforms verified:** NVIDIA Grace GB10 (aarch64)
**Status:** REVIEW
**Last updated:** 2026-11-26
---

# Session Plans

## Overview

A session plan decides, step by step, what an experiment does inside one continuous recording:
which goal runs next, with which workflow, and how long to wait before the next one. Without a
plan an experiment runs its fixed loop over tasks, providers and repetitions, unchanged. With a
`session_plan` block in the experiment profile, a plan loop replaces that loop for the call.

Each step is one of four kinds: a goal (task and workflow, run through the normal goal path with
retries, scoring and persistence), a load step (a goal held for a set time), a wait, or done. After
every goal the plan receives the outcome (success, attempt and run ids, start and end times) and
chooses the next step. The safety guard still gates every run: a plan never shortens the guard's
rest, and guard waits are never counted as plan pauses.

Plans are plugins in the entry point group `alems.harness.pacing`. The thermal extension provides
five:

| Plan | What it does |
| --- | --- |
| `back_to_back` | Each goal starts as soon as the previous one ends (guard rest only) |
| `fixed_pause` | A pause of `gap_factor × tau_s` after each goal, except the last |
| `matched_throughput` | Pauses chosen so the session completes goals at a target rate; a negative computed pause refuses the profile before anything starts |
| `linear_first` | The linear workflow first; the agentic workflow only when the linear goal failed |
| `calibration_steps` | A load task held for `hold_s`, then a rest of `rest_s`, repeated |

## Session Plan Rules { #session-plan-rules }

| Rule | What happens |
| --- | --- |
| Fixed loop unchanged | A profile without `session_plan` runs exactly as before |
| Checked before start | `alems thermal run --profile <file> --dry-run` checks the parameters and lists the planned steps without running anything; a real run repeats the same checks first |
| Order | Goal order comes from `goals`, `workflows`, `repeats` and `seed`; the same profile always gives the same order |
| No pause after the last goal | The recording's cooling tail covers the time after the last goal |
| Cooling constant | `tau_s` always carries `tau_status` (PROVISIONAL, PILOT_ONLY or MEASURED) and `tau_source`; a provisional value is never presented as measured |
| Guard first | A planned pause is a minimum: the actual gap is the planned pause or the guard's wait, whichever is longer; both are recorded |
| Labels | With a recording open, each plan writes `goal_slot` (per goal; for `linear_first` one slot for the linear goal and the agent goal that followed it), `pause` (per wait) and `calibration_step` (per hold) spans under the workload span; labels never move run boundaries |
| Profile identity | The recording stores the profile name, the SHA-256 of the profile file, the plan name and its parameters |

A sequencer plan can run a thermal profile as one step with the step kind `thermal_session`. It runs
the same checks when the sequencer plan is loaded, then the session; every goal run is linked to the
sequencer attempt.

### Generation settings (calibration load) { #generation-settings }

A calibration hold needs a sustained, controlled GPU load for its whole length. A profile can
add an optional `generation` block inside `session_plan`; it sends vLLM request settings for
that session only:

```yaml
session_plan:
  plugin: calibration_steps
  params: {load_task: calibration_steady_decode, workflow: linear, hold_s: 300, rest_s: 300, repeats: 3}
  generation:
    n: 4                    # output sequences per request (the load level)
    min_tokens: 30000       # exact length per sequence ...
    max_tokens: 30000       # ... min_tokens equal to max_tokens
    ignore_eos: true        # no early stop
    request_timeout_s: 360  # longer than hold_s
```

| Rule | What happens |
| --- | --- |
| Absent block | Requests, time limit and stored token timing are exactly as without the feature |
| Checked before start | Unknown keys, wrong types, a non-vLLM provider, or (for `calibration_steps`) unequal `min_tokens` and `max_tokens`, `ignore_eos` not true, or a time limit not longer than `hold_s` refuse the profile |
| One request per hold | With `load_task` of fixed length, one hold is one goal and one run, so the safety guard's rest never falls inside a hold |
| Recorded | The block is part of the profile file, so it is covered by the stored profile SHA-256 and parameters |
| Token timing | With `n` above 1, `llm_interactions.tpot_ms` and `token_throughput` are NULL; `completion_tokens` is the total over all sequences |

Fixed length fixes the work requested, not the power. The calibration analysis checks each hold
afterwards: the stored `completion_tokens` must equal `n` times `max_tokens` (each sequence is
capped at `max_tokens`, so only then did every sequence reach it), and the measured GPU power must
pass the stability limit. No check runs inside the measurement window.

## Platform Coverage

| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| NVIDIA Grace GB10 | aarch64 | goal path and continuous recording | scheduling | n/a | VERIFIED |
| Intel x86_64 | x86_64 | goal path and continuous recording | scheduling | n/a | PENDING |
| Apple M4 | arm64 | goal path and continuous recording | scheduling | n/a | PENDING |
| AMD Ryzen | x86_64 | goal path and continuous recording | scheduling | n/a | PENDING |

Plans contain no platform code; the status follows the continuous recording on each platform.

## Schema

| Table | One row per | Columns used by plans |
| --- | --- | --- |
| `te_session` | recording | `profile_id` (profile file name without extension), `profile_sha256`, `pacing_plugin` (plan name), `pacing_params_json` (plan parameters, keys sorted; NULL without a plan) |
| `spans` (vocabulary `thermal_session`) | labelled interval | kinds `goal_slot`, `pause`, `calibration_step` under `workload` |
| `span_attributes` | span attribute | `goal_slot`: goal_id, workflow, attempt_run_ids, success, agent_attempt; `pause`: planned_s, actual_s, rule; `calibration_step`: channel, level, hold_s, hold_achieved, settled |

Goals and their runs stay in `goal_execution`, `goal_attempt` and `runs`, as without a plan.
`settled` on a calibration step is left NULL by the plan; the calibration analysis decides it.

## Method Provenance

| Field | Value |
| --- | --- |
| method_id | none |
| provenance | not applicable (scheduling decisions, not measurements) |
| layer | experiment design |
| confidence | not applicable |

Plans store decisions and the parameters behind them. Planned pauses are stored next to the actual
gaps, so analysis can always use what happened rather than what was planned.

## Query Reference

**Which profile and plan produced each recording.** Answers: was this recording made with a session
plan, which profile file (by hash), and with which parameters? Applies to every platform. One row per
recording; plan columns are NULL or the defaults for recordings made without a plan.

```sql
SELECT session_id, profile_id, pacing_plugin, substr(profile_sha256, 1, 12) AS sha12,
       pacing_params_json
FROM te_session
ORDER BY session_id;
```

**Plan labels in the latest recording.** Answers: how many goal slots, pauses and calibration steps
did the plan write? Typical pilot values: 2 to 4 goal slots, 1 to 3 pauses.

```sql
SELECT kind, COUNT(*) AS n
FROM spans
WHERE trace_id = (SELECT global_session_id FROM te_session ORDER BY session_id DESC LIMIT 1)
GROUP BY kind
ORDER BY kind;
```

## Verification

1. Dry run: `alems thermal run --profile <profile> --dry-run` lists the steps and exits 0; a profile
   with a bad parameter exits 2 with one message.
2. Unit tests: `python -m pytest -q tests/test_session_plan.py tests/test_pacing_plans.py tests/test_thermal_session_step.py` passes.
3. One real session on a sandbox store, then both queries above: the plan name and parameters are
   stored, and the label counts match the dry run (one goal slot per goal or linear-first slot, one
   pause per wait).
4. `python scripts/test_exp_integrity.py --exp-id <id>` reports no failures for the session.

## Known Limitations

- **Provisional cooling constant**: `tau_s` is a provisional or pilot value until it is measured.
  Workaround: none — its status and source are stored with every recording.
- **Calibration load task**: pilot profiles use a short calculation task, so their holds may end
  early (`hold_achieved` false). Calibration profiles use `calibration_steady_decode` with a
  `generation` block.
  Workaround: none for pilots — read `hold_achieved` before using a step.
- **Server support not probed**: the `generation` block is refused for non-vLLM providers by name;
  if vLLM itself rejects a setting, the request fails and the hold is recorded as failed.
  Workaround: dry run, then check the first hold of a new server version.
- **Several sequences in one stream**: with `n` above 1 the stored response text interleaves the
  sequences and per-token timing is NULL; only the token total and the first and last token times
  are meaningful.
  Workaround: compute aggregate throughput as `completion_tokens` over the time from first to last token.
- **Sequencer brackets**: the sequencer runs idle measurement runs before and after every treatment
  step, including `thermal_session`, in addition to the session's own idle window.
  Workaround: account for the extra idle runs when analysing sequencer-driven sessions.
- **Absolute profile paths**: from versions before relative-path support, profiles must be given with
  a full path.
  Workaround: give the full path.

## Warm Start by Forced Heat Up { #warm-start-heat-v1 }

---
**Method ID:** warm_start_heat_v1
**Schema version:** no new tables (te_session spans heat_up and goal_slot with an arm attribute)
**Platforms verified:** none yet (NVIDIA Grace GB10 PENDING)
**Status:** REVIEW
---

### Overview
The `warm_start_pairs` session plan runs every (task, workflow) once cool and once warm.
A cool goal starts under the normal start gate. A warm goal is preceded by a `heat` step: forced decode chunks of a fixed number of tokens, sent to the session's own model through the same model configuration, until the safety guard's hottest temperature reaches `target_c`; the goal then starts at once, with no goal in between.
The heat step is not a goal: it creates no goal, attempt or run rows.
Pair order and the order of the two arms inside each pair are shuffled with the seed, so warm and cool goals interleave and the order is reproducible.
This separates the effect of the starting temperature from the effect of the goal that ran before, which observational sessions cannot do (there, a warm start always follows a hot goal).

### Configuration
A profile turns the plan on with its `session_plan` block; no code is needed.

```yaml
session_plan:
  plugin: warm_start_pairs
  prepare: bfcl                  # only when the goals include BFCL tasks
  params:
    goals: [factual_qa, tool_chain_execution, gsm8k_basic]
    workflows: [agentic]
    repeats: 1
    seed: 1215
    target_c: 65                 # heat until the guard's hottest temperature reaches this (C)
    max_s: 600                   # stop heating after this many seconds; the goal still runs, flagged
    chunk_tokens: 65             # forced tokens per heat request: hot decode rate x about 5 s
    heat_prompt: "Write a long, detailed technical essay. Keep writing until you are stopped."
    arms: [cool, warm]           # optional: [cool, warm] (default), [warm] or [cool]
```

| Parameter | Meaning |
|---|---|
| goals, workflows, repeats, seed | as in fixed_pause: every (task, workflow) once per arm per repeat, order from the seed |
| target_c | heat until the safety guard's hottest temperature is at or above this value |
| max_s | heating stops after this many seconds; the goal runs anyway and its heat_up span says reached false |
| chunk_tokens | tokens of one forced decode request; the temperature is checked between requests, so the overshoot is at most one request |
| heat_prompt | the prompt of every heat request (its text does not matter; the length is forced) |
| arms | which starts to run: both (default; interleaved by seed), only warm (heat before every goal), or only cool |

`chunk_tokens` should be the model's decode rate when hot times a few seconds; a model's hot rate can be read from a single call calibration session.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|---|---|---|---|---|---|
| NVIDIA Grace GB10 | aarch64 | safety guard thermal zones (hottest temperature), vLLM forced decode | warm start | 0.9 | PENDING |
| Any platform with thermal zones and a served model | any | same | warm start | 0.9 | PLANNED |

### Schema
No new tables. Each heat step writes a `heat_up` span on the recording's time line with target_c, start_c, end_c, reached, max_s, actual_s and the reason when not reached; each goal writes a `goal_slot` span with `arm` cool or warm.
The heat interval lies outside every goal window; its energy is read from the recording's meters over the span.

### Method Provenance
MEASURED, layer orchestration, confidence 0.9: the start temperature of a warm goal is measured by the same sensors as the cool arm's gate. The temperature is checked between chunks, so a warm start can exceed the target by up to one chunk of heating (end_c records the exact value). Reaching 1.0 would need the heat to stop exactly at the target, which chunked requests cannot do.

### Query Reference
**Heat ups per session and whether each reached the target.**
```sql
SELECT session_id, name, json_extract(attrs_json, '$.start_c') AS start_c,
       json_extract(attrs_json, '$.end_c') AS end_c, json_extract(attrs_json, '$.reached') AS reached
FROM te_span WHERE kind = 'heat_up' ORDER BY session_id, start_ns;
```
**Goals by arm.**
```sql
SELECT session_id, json_extract(attrs_json, '$.arm') AS arm, COUNT(*) AS goals
FROM te_span WHERE kind = 'goal_slot' GROUP BY session_id, arm;
```
(Table and column names follow the recording's span table; check `.schema` of the span table on your store before use.)

### Verification
1. Dry run of a warm_start_pairs profile lists, per pair, a heat step before every warm goal.
2. A short real session: every warm goal has a heat_up span with reached true and end_c at or above target_c; no goal rows exist for the heat steps.

### Known Limitations
- **Overshoot**: up to one chunk of heating past the target. Workaround: smaller chunk_tokens.
- **Target not reached**: when max_s passes first, the goal still runs and the span records reached false with the real start temperature.
