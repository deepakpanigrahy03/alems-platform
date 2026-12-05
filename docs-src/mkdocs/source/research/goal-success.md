---
**Method ID:** success_assessment_v1, rescore_v1
**Schema version:** 139 (goal_execution success_assessed, success_criterion, success_assessed_by)
**Platforms verified:** NVIDIA Grace GB10 (aarch64)
**Status:** REVIEW
**Last updated:** 2026-12-05
---

# Goal Success Under a Declared Criterion

## Success Assessment { #success-assessment-v1 }

### Overview
Success is a judgment, not a fact.
The store keeps the facts: a goal completed when it has a winning run (`goal_execution.winning_run_id`); each attempt may carry a correctness verdict (`goal_attempt.pass_fail`) and a score (`goal_attempt.normalized_score`).
The judgment is stored apart: `success_assessed` is 1 or 0 under the criterion named in `success_criterion`, written by the assessor named in `success_assessed_by`.
The historical column `goal_execution.success` keeps its stored meaning, "the goal completed".
One analysis set uses one criterion (energy law G10).

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| NVIDIA Grace GB10 | aarch64 | goal_execution, goal_attempt | SUCCESS | 1.0 | VERIFIED |
| Intel i7-1165G7 | x86_64 | goal_execution, goal_attempt | SUCCESS | 1.0 | PENDING |
| Apple M1 Pro | arm64 | goal_execution, goal_attempt | SUCCESS | 1.0 | PENDING |

### Schema
| Column | Type | Meaning |
|---|---|---|
| goal_execution.success_assessed | INTEGER 0/1, NULL | met the criterion; NULL means not assessed, never 0 for unknown |
| goal_execution.success_criterion | TEXT | completed, pass_fail, or score>=X |
| goal_execution.success_assessed_by | TEXT | runtime, or rescore:v1:<scorer version> |

### Method Provenance
method_id `success_assessment_v1`, CALCULATED, layer application, confidence 1.0.
Formula: a goal that did not complete is 0 under every criterion; otherwise completed gives 1, pass_fail gives the winning attempt's pass_fail, score>=X gives 1 when normalized_score is at least X; a missing fact gives NULL.
Confidence is 1.0 because the rule is a deterministic function of stored facts; the correctness of those facts is the scorer's confidence, recorded under rescore_v1.

### Query Reference
**Success share under one criterion**: answers how many goals met the criterion, per workflow.
Applies to every platform. Expected output: one row per workflow type.
```sql
SELECT workflow_type, success_criterion,
       SUM(success_assessed = 1) AS met, SUM(success_assessed = 0) AS not_met,
       SUM(success_assessed IS NULL) AS not_assessed
FROM goal_execution GROUP BY workflow_type, success_criterion;
```

### Verification
```bash
alems validate energy --last 50     # laws G8, G9 and G10 hold
```

### Known Limitations
- **Criterion choice**: the criterion is declared by the analysis, not measured. Workaround: report it with every success figure.
- **Open answers**: tasks without a deterministic rule stay NULL until a judge is assessed. Workaround: None, accept NULL.

## Post Run Rescore { #rescore-v1 }

### Overview
`alems rescore` scores stored answers after the run, CPU only, with deterministic rules per task (`config/rescore_rules.json`): contains, contains_all, contains_any, numeric, all_numbers, mcq_letter, unit_tests, prompt_reqs, tools_ok, unknown.
The scored text is the last non empty response of the goal's winning run.
A dry run is the default; `--apply` needs `--backup` and copies the store before any write.
A value already stored is kept unless `--reassess` is given.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| NVIDIA Grace GB10 | aarch64 | llm_interactions, orchestration_events | CORRECTNESS | 0.9 | VERIFIED |
| Intel i7-1165G7 | x86_64 | llm_interactions, orchestration_events | CORRECTNESS | 0.9 | PENDING |

### Schema
Writes `goal_attempt.pass_fail` and `goal_attempt.normalized_score` of the winning attempt, then assesses the goal (Success Assessment above) with `success_assessed_by = rescore:v1:<scorer commit>`.

### Method Provenance
method_id `rescore_v1`, CALCULATED, layer application, confidence 0.9.
Confidence is not 1.0 because answer extraction from free text can misread an answer (a number inside reasoning taken as the final answer, a listed option taken as a choice).
The option list rule and the final number rule reduce this; a reviewed audit sample of each rule would raise it.
Goals whose text the rules cannot judge stay NULL rather than guessed.

### Query Reference
**Goals by scoring outcome**: answers how many goals each rescore pass judged.
```sql
SELECT success_assessed_by, success_assessed, COUNT(*)
FROM goal_execution WHERE success_assessed_by LIKE 'rescore:%'
GROUP BY 1, 2;
```

### Verification
```bash
alems rescore --audit /tmp/rescore_audit.csv     # dry run: counts before and after, nothing written
```

### Known Limitations
- **Open tasks**: research, planning and synthesis answers have no deterministic rule. Workaround: a fixed judge model, never judging its own answers (not yet implemented).
- **Shared runs**: a run shared by more than one goal is ambiguous and stays NULL. Workaround: None, accept NULL.

## Judge Assessment for Open Tasks { #rescore-judge-v1 }

### Overview
Goals without a deterministic rule (open research, planning, analysis, debugging and coding tasks) are graded by a judge model under a rubric for their task type (`config/rescore_judge.yaml`).
The judge sees the task prompt and the final answer only, never the model name or provider.
A judge never grades an answer of its own model family.
A second judge from another family grades a stratified random 10 % sample, and the agreement is reported as Cohen's kappa next to any success figure that uses the judge criterion.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| Any (hosted primary judge) | any | NVIDIA NIM API | CORRECTNESS | 0.8 | PENDING |
| NVIDIA Grace GB10 (local second judge) | aarch64 | vLLM | CORRECTNESS | 0.8 | PLANNED |

### Schema
| Column (rescore_judgments) | Meaning |
|---|---|
| goal_id, judge_role | the goal and primary or second |
| judge_model, judge_rev, judge_family, answer_family | who judged whom; rev is the weights revision, or the date for a hosted judge |
| rubric_version, prompt_sha256 | what the judge was asked |
| pass, score, reason, raw_json | the verdict, kept in full |
| null_reason | why there is no verdict (judge_unavailable, judge_invalid_output, http_NNN) |

Primary verdicts also set `goal_execution.success_assessed` with `success_criterion = judge` and `success_assessed_by = rescore:v1:judge=<model>:rev=<rev>:thinking=<on|off>:rubric=<ver>:prompt=<sha>:date=<day>`.
Introduced in schema version 141.

### Method Provenance
method_id `rescore_judge_v1`, CALCULATED, layer application, confidence 0.8.
Confidence is not 1.0 because a judge model can misgrade: it may prefer longer answers or miss an error in code it cannot run.
The rubric names checkable criteria, the judge is blind to the producer, the family rule removes self preference, and the second judge measures how often two independent judges agree; a reported kappa near 1 would justify a higher value.

### Query Reference
**Judge verdicts per task type and agreement pairs**: answers how many open goals passed under the judge and how many have a second verdict.
```sql
SELECT rubric_version, judge_role, SUM(pass = 1) AS pass, SUM(pass = 0) AS fail, SUM(pass IS NULL) AS no_verdict
FROM rescore_judgments GROUP BY rubric_version, judge_role;
```

### Verification
```bash
alems rescore --judge primary --limit 20 --audit /tmp/judge_pilot.csv   # dry run: 20 verdicts with reasons, nothing written
alems rescore --kappa                                                    # agreement report
```

### Known Limitations
- **Judge error**: a judge can misgrade an answer. Workaround: the second judge and kappa; review of the pilot reasons.
- **Hosted judge changes**: a hosted model can change or be retired behind its name. Workaround: the date and the full reply are stored with every verdict.

