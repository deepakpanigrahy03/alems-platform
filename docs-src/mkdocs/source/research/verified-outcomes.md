# Verified Outcomes { #verified-outcome-v1 }

## Overview

A goal attempt is scored by a deterministic verifier, never by the agent's own judgement and never by a language model judge. Each attempt receives four outcome fields that separate why an attempt did or did not count:

| Field | Meaning |
|---|---|
| `completed` | the agent returned a final answer |
| `verified_correct` | the verifier found the answer correct (1) or incorrect (0) |
| `infra_failure` | the run failed for engine, network or harness reasons, not the model |
| `verifier_failure` | the verifier itself could not decide (missing input, exception, pre snapshot run) |

Rules: `completed = 0` implies `verified_correct = 0`; `verified_correct` is NULL only when `infra_failure` or `verifier_failure` is 1. Energy per verified correct goal is therefore computed over answers that were checked, and failures of the measurement setup never count as wrong answers.

Verifiers per task type:

| Verifier | Tasks | Correct when |
|---|---|---|
| `code_exec` | code generation and bug fixing | the extracted function passes hidden cases in an isolated subprocess |
| `code_or_formula` | debugging tasks with a formula answer | the extracted function passes its cases, else the answer states the formula |
| `bfcl_state` | BFCL multi turn tasks | the call sequence matches the ground truth state under the upstream checker |
| `fixture_check` | tool tasks on frozen inputs | the answer and written files contain values recomputed on the frozen inputs |
| `grounded_check` | open analysis and planning tasks | every cited number is a stored tool value or a sum, mean, difference or ratio of two |

Expected values for `fixture_check` are recomputed inside the verifier from the frozen inputs: the run's stored queries are rerun on the snapshot, the stub's own functions are called on the snapshot, calculator expressions are re-evaluated. Values are never read from the run's own tool replies.

Verification runs at goal end for every entry path and can be repeated with `alems rescore` (dry run by default; writes only with `--apply --backup`).

## Platform Coverage

Verification is software only and reads the store; it does not depend on the measurement platform.

| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|---|---|---|---|---|---|
| NVIDIA Grace GB10 | aarch64 | stored runs, frozen snapshot | outcome verification | see Method Provenance | VERIFIED |
| Intel i7-1165G7 | x86_64 | stored runs, frozen snapshot | outcome verification | see Method Provenance | PENDING |
| AMD Ryzen | x86_64 | stored runs, frozen snapshot | outcome verification | see Method Provenance | PENDING |
| Apple M1 Pro | arm64 | stored runs, frozen snapshot | outcome verification | see Method Provenance | PENDING |

`code_exec` isolation is platform specific: network namespace (`unshare_net`) where available, otherwise proxy variables removed and sockets blocked (`proxy_off_socket_block`); the method used is recorded in the evidence of every verdict.

## Schema

| Table | Column | Type | Semantics | Since |
|---|---|---|---|---|
| goal_attempt | completed | INTEGER | 1 when the agent returned a final answer | schema v145 |
| goal_attempt | verified_correct | INTEGER | 1 correct, 0 incorrect, NULL when infra or verifier failure | schema v145 |
| goal_attempt | infra_failure | INTEGER | 1 when the run failed outside the model | schema v145 |
| goal_attempt | verifier_failure | INTEGER | 1 when the verifier could not decide | schema v145 |
| goal_attempt | verifier_version | TEXT | version of the verifier code | schema v145 |
| goal_attempt | verifier_evidence | TEXT | JSON: how (verifier and reason), mode (strict or lenient), checks, cases, isolation | schema v145 |
| orchestration_events | tool_args_json | TEXT | arguments of the tool call (JSON, 4 KB limit) | schema v145 |
| orchestration_events | tool_result_json | TEXT | result of the tool call, never empty (JSON, 4 KB limit) | schema v145 |
| orchestration_events | fixture_version | TEXT | sha256 over the frozen inputs, `live` outside benchmark mode, `bfcl_env` for BFCL tools | schema v145 |
| runs | stub_snapshot_sha256 | TEXT | hash of the store snapshot served in benchmark mode | schema v145 |
| span_annotations | annotation_type = raf.scorer_output | TEXT | the BFCL scorer input of every attempt, pass or fail | schema v145 |
| v_tool_failure_cause | cause | TEXT | cause class of a failed tool call | schema v150 |

Values of `verifier_evidence.how`: `code_exec`, `code_or_formula`, `bfcl_state`, `fixture_check`, `grounded_check`, `not_completed`, `not_applicable_linear`, `pre_snapshot`, `no_scorer_output_stored`, `bfcl_scorer_failed: <reason>`, `fixture_check_verifier` (a check could not be computed).

Values of `v_tool_failure_cause.cause`: `empty_arguments`, `wrong_argument_name`, `invalid_sql`, `stub_unreachable`, `other`, and `not_recorded` for calls before schema v145 (arguments not stored).

## Method Provenance

| Field | Value |
|---|---|
| method_id | verified_outcome_v1 |
| provenance | DERIVED |
| layer | application |
| formula | `verified_correct = V_task(answer, files, frozen inputs)`; energy per verified correct goal $E_{vc} = \sum E_{goal} / \sum verified\_correct$ |

Confidence per verifier, with justification (PDS-6):

- **code_exec 0.95.** Hidden cases cover the specified behaviour including edge cases (empty input, negatives, large values, in place and returning variants). Not 1.0 because a finite case set cannot prove correctness for all inputs. To reach 1.0 would need formal verification against a specification. Effect: a function correct on the cases but wrong elsewhere is counted correct; with 6 to 12 cases per task this affects few answers.
- **bfcl_state 0.98.** Scores with the upstream BFCL checker on the stored call list. Not 1.0 because the upstream checker has known disagreements with its own ground truth in a small number of turns. To reach 1.0 those turns would need correction upstream.
- **fixture_check 0.90.** Values recomputed on frozen inputs and matched within 1 percent, allowing unit and percent rewrites and the rounding the answer shows. Not 1.0 because an answer can state a correct number in a form the matcher does not parse, or a coincidental number can match. To reach 1.0 would need structured answers. Effect: small, both directions.
- **grounded_check 0.60.** Checks only that cited numbers come from stored tool values (or a sum, mean, difference or ratio of two); it does not judge the quality of the analysis or plan. Not 1.0 by design: grounding is not correctness. Results are reported as grounding rates, never pooled with correctness.

Strict and lenient: tasks whose prompt states one definition are verified strictly (one accepted answer). Lenient mode (several accepted definitions) exists only to rescore runs made before a task's strict version; the mode is in the evidence and the two are never pooled. A task's strict version is a new task id with `task_version` in the task catalogue.

## Query Reference

**Verified correctness per task and workflow.** Answers: how often each task is solved, and how often the setup failed. Applies to all platforms. One row per task and workflow.

```sql
SELECT ge.task_id, ge.workflow_type, COUNT(*) AS attempts,
       SUM(ga.verified_correct) AS correct, SUM(ga.verifier_failure) AS verifier_failures,
       SUM(ga.infra_failure) AS infra_failures
FROM goal_attempt ga JOIN goal_execution ge ON ge.goal_id = ga.goal_id
WHERE ga.verifier_version IS NOT NULL
GROUP BY ge.task_id, ge.workflow_type ORDER BY ge.task_id, ge.workflow_type;
```

**Energy per verified correct goal.** Answers: what one correct answer costs in joules, per task. Applies to all platforms. NULL when no goal of a task was verified correct.

```sql
SELECT ge.task_id, ge.workflow_type,
       ROUND(SUM(ge.total_energy_uj) / 1e6 / NULLIF(SUM(ga.verified_correct), 0), 1) AS joules_per_correct_goal
FROM goal_attempt ga JOIN goal_execution ge ON ge.goal_id = ga.goal_id
WHERE ga.verifier_version IS NOT NULL AND ga.verifier_failure = 0 AND ga.infra_failure = 0
GROUP BY ge.task_id, ge.workflow_type ORDER BY ge.task_id;
```

**Strict and lenient kept apart.** Answers: which verdicts used one stated definition and which used several. Applies to fixture_check tasks. Mode is NULL for verdicts of other verifiers.

```sql
SELECT json_extract(ga.verifier_evidence, '$.mode') AS mode, ge.task_id, COUNT(*) AS attempts,
       SUM(ga.verified_correct) AS correct
FROM goal_attempt ga JOIN goal_execution ge ON ge.goal_id = ga.goal_id
WHERE json_extract(ga.verifier_evidence, '$.how') = 'fixture_check'
GROUP BY mode, ge.task_id;
```

**Why the verifier could not decide.** Answers: which reasons left attempts unverified (for example runs before the frozen snapshot). Applies to all platforms.

```sql
SELECT json_extract(verifier_evidence, '$.how') AS reason, COUNT(*) AS attempts
FROM goal_attempt WHERE verifier_failure = 1 GROUP BY reason ORDER BY attempts DESC;
```

**Runs per fixture version.** Answers: which frozen input set each run used; runs on different versions are never pooled. Applies to all platforms.

```sql
SELECT fixture_version, COUNT(DISTINCT run_id) AS runs
FROM orchestration_events WHERE event_type = 'tool_call' GROUP BY fixture_version;
```

**Failed tool calls by cause.** Answers: whether tool failures come from the model's arguments or from the setup. Applies to all platforms.

```sql
SELECT tool_name, cause, COUNT(*) AS calls FROM v_tool_failure_cause GROUP BY tool_name, cause ORDER BY tool_name, calls DESC;
```

**BFCL scorer input per attempt.** Answers: does every agentic BFCL attempt carry exactly one stored scorer input (required for rescoring). Applies to all platforms; expected value 1 per attempt.

```sql
SELECT ga.attempt_id,
       (SELECT COUNT(*) FROM span_annotations sa WHERE sa.span_id = ga.span_id
         AND sa.annotation_type = 'raf.scorer_output') AS scorer_inputs
FROM goal_attempt ga JOIN goal_execution ge ON ge.goal_id = ga.goal_id
WHERE ge.task_id LIKE 'bfcl_%' AND ge.workflow_type = 'agentic';
```

## Verification

1. Unit tests of the verifiers (controls: correct and incorrect answers, stale tool replies, missing snapshot):
   `venv/bin/python3 -m pytest -q tests/test_verifiers.py tests/test_verifiers_code.py tests/test_46_18c3.py tests/test_46_18c3b.py tests/test_46_18c2d.py`
2. Benchmark mode refuses a changed input: `ALEMS_BENCHMARK=1 venv/bin/python3 -c "from core.execution.tools import fixtures as f; print(f.activate()['fixture_version'])"` prints the frozen version or raises.
3. Dry run rescore of a store, audit to CSV, nothing written: `venv/bin/alems rescore --store <store> --audit /tmp/rescore_audit.csv`.
4. Every query in this document runs without error on the store: run each block with `sqlite3 -readonly <store>`.
5. After a live run: each agentic BFCL attempt shows one scorer input (query above) and every attempt of a verified task carries `verifier_version`.

## Known Limitations

- **Grounding is not quality**: grounded_check verifies that cited numbers come from the data, not that the analysis or plan is good. Workaround: report grounding rates separately; no language model judge is used.
- **Pre snapshot runs**: fixture_check and grounded_check give no verdict for runs whose tool calls lack the frozen fixture version (all runs before benchmark mode). Workaround: None, accept verifier_failure with reason pre_snapshot; rerun if a verdict is needed.
- **Tool arguments before schema v145**: arguments were not stored, so earlier failed tool calls cannot be classified (cause not_recorded). Workaround: None, accept not_recorded.
- **Linear tool tasks**: a single model call without tools cannot attempt a tool or BFCL task; these attempts are not applicable (all outcome fields NULL). Workaround: None, by design.
- **Open text tasks**: tasks without a fixed answer (for example literature synthesis) have no verifier (type unknown, correctness NULL). Workaround: None, accept NULL.
- **4 KB argument and result limit**: very long tool arguments or results are truncated in storage; a file written in one long call may be checked on its first 4 KB only. Workaround: tasks keep outputs short.
- **Model tool calling**: a model that writes tool calls as prose or uses wrong argument names scores 0 or fails its tools; this is a model result, recorded with its cause, not a verifier error.
- **Lenient verdicts**: several accepted definitions measure the prompt's ambiguity as well as the model. Workaround: lenient verdicts are reported separately and never pooled with strict ones.

## Aborted attempts (46.18, v151 and v152)

An attempt that is cut off by a heat stop, sensor loss, crash or kill never finishes.
When the sequencer resumes, it closes every goal attempt still running as status `cancelled` and sets `abort_reason` to one of `heat_stop`, `sensor_loss`, `crash` or `killed`.
No other code path sets a goal attempt to `cancelled`, so `abort_reason` is what marks it; the sequencer's own step cancel callback is unrelated.

When `abort_reason` is set, `outcome` and `run_id` carry no meaning.
They keep the placeholders written when the attempt started (`failure` and -1), because both columns are NOT NULL and table rebuilds are not allowed.

Analysis never sees these rows.
The view `v_goal_attempt` is `goal_attempt` without them, and every analysis view, law, scoring path and export reads it.
Writers, persistence and integrity checks read the table itself.
A test fails if any other code reads `goal_attempt` directly.

A failure that happens before any run is saved is not aborted.
It is a real failure: status `failed`, outcome `failure`, no `abort_reason`, and run_id -1 meaning "no run saved".
