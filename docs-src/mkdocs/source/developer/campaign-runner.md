# Campaign Runner

## Overview

`alems campaign run <campaign file>` runs a whole campaign (server steps, sequence plans,
waits) unattended on one machine. Two processes share the work, each with one authority:

| Process | Authority | Does |
| --- | --- | --- |
| Campaign runner | orchestration | steps in order, checks, retries, server actions, campaign journal and store records |
| Workload watchdog (heatguard) | safety | owns the running workload's process group, 1 s thermal policy, stop, idle verification, its own journal |

The runner never samples temperature and never decides a thermal stop. The watchdog stops
a workload on its own, at its own interval, whatever the runner is doing, and reports the
stop as an event. If the runner dies, the watchdog stops the workload once the runner
heartbeat has not changed for the configured limit (60 s by default), and waits for an operator.

## Campaign file

YAML inside the sandbox, checked before anything runs. Example (also kept in the repository
as `config/examples/campaigns/example_campaign.yaml` and checked by the test suite):

```yaml
campaign: example_two_plans
machine_profile: example_profile          # logical name, never a hostname
steps:
  - server: {engine: vllm, model: Mistral-7B-Instruct-v0.3, settings: default}
  - plan: sequence_plans/example_block_1.yaml
  - wait: {seconds: 600}
  - plan: sequence_plans/example_block_2.yaml
checks: [memory, stall, model_server, other_users]
retries: {per_plan: 5, per_campaign: 20}
thermal: {max_interruptions: 12, max_elapsed_h: 48}
settings: {memory_floor_pct: 30, memory_stop_floor_pct: 12, stall_min: 30}
```

Plan paths must resolve inside the sandbox. The resolved configuration is frozen at start:
every input file is copied and hashed into a snapshot, and a change on disk afterwards stops
the campaign. Finished steps are never rerun.

## Verdicts

| Verdict | Before a step | During a step | After exit |
| --- | --- | --- | --- |
| `ok` | start | continue | completion decision |
| `wait` | do not start; check again | not allowed: treated as a check error (`give_up`) | hold the next step |
| `stop_and_resume` | treated as `wait` | the watchdog stops the workload; when all checks are ok again, the same plan resumes as a new attempt | resume the same plan |
| `give_up` | stop the campaign | stop the workload (through the watchdog) and the campaign | stop the campaign |

A check exception, a check that gives no answer within its time limit (10 s), or an unknown
verdict is `give_up`, never `ok`. No before-step wait lasts forever.

## Checks

Checks only read; they never start, stop or signal anything. Each declares the platforms and
capabilities it needs; a requested check this machine cannot support refuses the campaign,
unless the operator drops it with `--drop-check NAME` (recorded on the run).

| Check | Reads | Behaviour |
| --- | --- | --- |
| `thermal` | watchdog status | before a step: wait until the watchdog reports start conditions met (always on) |
| `memory` | Linux `MemAvailable`/`MemTotal`; macOS `memory_pressure` | wait below the floor before a step; stop and resume below the stop floor during one |
| `stall` | sequencer progress heartbeat; recorder heartbeat per source | no progress: stop and resume; recorder stale for any main source: give up (record-and-continue only as an explicit diagnostic mode that flags the data) |
| `model_server` | `/v1/models` | wait until the expected model answers; stop and resume if it stops answering |
| `other_users` | GPU process list | wait while another user's GPU work runs; if processes cannot be enumerated, refuse (never assume idle). Covers GPU contention only |

## Retries

Two counters. Failure recoveries (kills, stalls, memory stops, server failures): `per_plan`
recoveries after the first execution of a plan, `per_campaign` in total; reaching either
stops the campaign. Thermal interruptions are counted separately and never use the failure
budget; reaching the `thermal` limit pauses the campaign for operator review. A retry is
always a new attempt; an interrupted attempt stays stored as interrupted.

Completion is decided from the sequencer's own session state: a zero exit with an incomplete
session is an error, and a non-zero exit with a complete session is complete (recorded).

## Journal and records

Every critical transition is written to `<sandbox>/artifacts/campaign/<run_id>.jsonl` and
flushed to disk before the action happens, then ingested into the store idempotently, keyed
by `(campaign_run_id, seq)`. Watchdog events keep their own identity `(watchdog_id, seq)` and
are linked, never renumbered. Store tables: `campaign_runs` and `campaign_events`.

The runner records why it initiated any stop (`initiated_by`: watchdog_thermal, memory,
stall, server, operator, campaign_end) before signalling. A termination it did not send is
`external_terminate` or `external_kill`; causes are never inferred from the exit code alone.

## Runner and watchdog protocol

Commands (`supervise`, `stop`, `resume`, `reconcile`, `status`) carry a unique `command_id`,
are journalled before they are sent, and are acknowledged by the watchdog. A repeated command
with the same id returns the first outcome and does nothing again. After a restart, a command
with no recorded outcome is resolved by asking the watchdog before anything is retried.

## Machine lock

One OS-level advisory lock per machine (`flock`), taken by `alems campaign run` and by direct
`alems sequence`. The runner's own sequencer children are let through by a token in their
environment. The lock records pid and process start time; no process-name matching.

## Commands

```bash
alems campaign run campaigns/example_campaign.yaml --watchdog-dir ~/heatguard/state --detach
alems campaign status
alems campaign run campaigns/example_campaign.yaml --run-id <run id from status>   # continue after a crash
```

## Heatguard guard and start gate

Every plan step runs under heatguard when `settings.guard` is `heatguard` (the
default). heatguard is the circuit breaker; the campaign runner decides what runs.
The runner passes no temperature levels: each machine's stop, warning, ceiling and
start cap come from heatguard (`heatguard levels`), and are written to the journal
(`levels_logged`) before every batch.

```
alems campaign run <file>
  └─ heatguard run --set after_heat_stop=return --set start_gate=false -- alems sequence <plan>
```

| `settings.guard` | Behaviour |
|---|---|
| `heatguard` (default) | plans run under heatguard; refused if heatguard is not installed |
| `watchdog` | the file based watchdog protocol below, unchanged |
| `none` | no thermal guard, for tests only; refused when heatguard reports a platform that requires a guard (NVIDIA Grace GB10) or cannot report one |

**Exit codes and what the runner does**

| heatguard exit | Meaning | Runner |
|---|---|---|
| 0 | done | completion from the session state |
| 77 | heat stop, machine idle | counted as a thermal interruption; cool to `resume_max_c`, pass the gate, resume |
| 78 | sensor loss | campaign paused for review |
| 79 | heat stop, idle not confirmed | campaign paused for review |
| 80 | memory low | campaign paused for review |
| 81 | hard ceiling | campaign paused for review |
| 4 (from `alems sequence`) | nothing ran | campaign paused for review |
| other | the batch failed by itself | failure recovery under `retries` |

The workload output is appended to `workload_output.log` in the campaign run
folder, with one header line per start giving the start number, time and the
previous stop. Every stop record in the journal carries the exit code and the
last 50 output lines.

**Start gate**

A `calibrate_gate` step measures the loaded idle (model server running, no
requests) for the plans that follow; see the method
[Start Gate from Loaded Idle](../research/safety-guard.md#gate-loaded-idle-median-v1).
Before every launch and resume the runner waits until the hottest fresh reading
stays at or below the gate for `hold_s`. It journals `gate_wait` every minute,
`gate_warning` once after 30 minutes, and never times out unless
`max_gate_wait_s` is set (then the campaign is paused for review).

```yaml
settings:
  guard: heatguard
  gate: calibrated        # or a number in C (logged as manual), or omit: heatguard start cap
  margin_c: 3
  hold_s: 120
steps:
  - server: {engine: vllm, model: <model>}
  - calibrate_gate: {settle_s: 300, measure_s: 600, interval_s: 5}
  - plan: plans/<plan>.yaml
retries: {per_plan: 2, per_campaign: 5}
thermal: {max_interruptions: 3}
```

Not yet implemented: the `recalibrate` gate policy (only `hold`), and detection
of unrelated desktop load during calibration. Calibrate with the desktop quiet.

## Known Limitations

- **Server start and stop**: the runner verifies and drains servers, but engine start and stop
  actions are not yet provided by the engines; a server step whose model is not already
  answering stops the campaign with a clear reason.
- **Heartbeat writers**: the stall check reads the sequencer progress and recorder heartbeat
  files; until the sequencer and recorder write them, it falls back to log growth (recorded as a
  secondary signal).
- **Protection claims**: passing the tests shows the specified behaviour under the tested
  conditions, not safety under every failure. Results from machines whose watchdog profile is
  provisional or observe-only are never described as thermally protected.
