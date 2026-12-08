# Campaign Supervisor

Long measurement campaigns run for many hours without anyone watching. The campaign supervisor runs a list of sequence plans one after another, recovers from the failures that stop unattended campaigns, and records every failure as an event.

Script: `scripts/tools/campaign_supervisor.py` (standard library only; Linux and macOS).

## What it does

For each plan, in the order given, the supervisor runs `scripts/tools/sequence_start_or_resume.py` from the sandbox folder. That launcher starts the plan, or resumes its open session if one exists. A session that was interrupted reruns in full as a new attempt; the interrupted attempt stays stored and is never counted.

| Situation | How it is detected | What the supervisor does |
| --- | --- | --- |
| Plan finished | exit code 0 | Moves to the next plan |
| Process killed by the operating system (for example out of memory: `Killed: 9`) | exit code -9, -15, 137 or 143 | Records the event and the free memory, waits until free memory is above `--min-free-pct` (at most 15 minutes), then resumes the same plan |
| Stall: the process is alive but writes nothing | the run log does not grow for `--stall-min` minutes | Stops the process group (terminate, then kill after 60 s), records the event, resumes the same plan |
| Resume limit reached | exit code 3 from the launcher | Stops the chain and records why |
| Any other exit code | anything else | Stops the chain and records why. It never restarts a plan that may already have finished |
| Too many recoveries | more than `--max-retries` kills or stalls on one plan | Stops the chain |

It never writes to the experiment store and never changes data. It recovers and records; the cause of a failure still needs its own fix.

## Usage

Run from anywhere, with the sandbox's Python environment active:

```bash
python scripts/tools/campaign_supervisor.py \
  --machine laptop1 \
  --sandbox ~/sandboxes/my-study \
  --detach \
  ~/sandboxes/my-study/sequence_plans/block1.yaml \
  ~/sandboxes/my-study/sequence_plans/block2.yaml
```

`--detach` leaves the terminal: closing it does not stop the chain.

Check progress at any time:

```bash
python scripts/tools/campaign_supervisor.py --machine laptop1 --sandbox ~/sandboxes/my-study --status
```

Start the supervisor only when no other plan runs on the machine. Two plans on one machine share the chip and spoil both measurements.

### Options

| Option | Default | Meaning |
| --- | --- | --- |
| `--machine` | required | Name used in the file names and records |
| `--sandbox` | required to run | Sandbox folder the plans run in |
| `--start-or-resume` | the launcher next to this script | Path to `sequence_start_or_resume.py` |
| `--max-resumes` | 5 | Passed to the launcher: resumes allowed per session |
| `--max-retries` | 5 | Kills or stalls allowed per plan before the chain stops |
| `--stall-min` | 30 | Minutes without log output that count as a stall |
| `--min-free-pct` | 30 | Free memory (percent) to wait for before resuming after a kill |
| `--poll-s` | 5 | Seconds between checks |
| `--log-dir` | `<sandbox>/artifacts/supervisor` | Folder for the status file, event log and run log |
| `--log` | `supervised_<machine>_<time>.log` in the log folder | Run log path |
| `--detach` | off | Run in the background, independent of the terminal |
| `--status` | off | Print the status file and the last five events, then exit |

## Files it writes

All in the log folder.

| File | Content |
| --- | --- |
| `supervisor_<machine>.status.json` | Rewritten every minute: `state` (starting, running, waiting_for_memory, stopped, done), `plan`, `plan_index`, `plans_total`, `retries`, `last_event`, `heartbeat`, `free_mem_pct`, `child_pid` |
| `supervisor_<machine>.events.jsonl` | One line per event, append only: `time`, `machine`, `event`, `plan`, `free_mem_pct`, plus `exit_code`, `retry`, `why` where they apply |
| `supervised_<machine>_<time>.log` | The full output of every launcher run |

Events: `chain_start`, `plan_start`, `plan_done`, `killed`, `stall`, `resuming`, `chain_stopped`, `chain_done`.

Free memory is read from `/proc/meminfo` (`MemAvailable` / `MemTotal`) on Linux and from `memory_pressure` on macOS. It is recorded as missing when it cannot be read.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | All plans finished |
| 1 | Chain stopped: resume limit or an unexpected exit code |
| 2 | Chain stopped: retry limit for kills or stalls |

## Example: a killed run is resumed

An in-process model on a machine with little memory is killed by the operating system during a long session. The event log shows:

```
{"time": "...", "event": "plan_start", "plan": "block1.yaml", "free_mem_pct": 54.0}
{"time": "...", "event": "killed", "plan": "block1.yaml", "free_mem_pct": 9.0, "exit_code": -9, "retry": 1}
{"time": "...", "event": "resuming", "plan": "block1.yaml", "free_mem_pct": 51.0, "free_mem_pct_now": 51.0}
{"time": "...", "event": "plan_done", "plan": "block1.yaml", "free_mem_pct": 50.0}
```

The killed session reran as a new attempt; finished sessions were not repeated. A free-memory value that falls from session to session points to memory not being released between sessions.

## Using the event log

The event log is a record of how often and why a campaign was interrupted. Summarise it with:

```bash
grep -o '"event": "[a-z_]*"' ~/sandboxes/my-study/artifacts/supervisor/supervisor_laptop1.events.jsonl | sort | uniq -c
```

## Tests

`tests/test_campaign_supervisor.py` uses a fake launcher (no store, no hardware): two plans in a row, a killed run resumed, a stall detected and resumed, resume limit, an unexpected exit never restarted, retry limit, and the status report.
