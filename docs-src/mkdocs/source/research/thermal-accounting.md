---
**Method ID:** thermal_account_heatspan_v1
**Schema version:** 148
**Platforms verified:** nvidia_grace, apple_silicon, intel_x86
**Status:** REVIEW
**Last updated:** 2026-12-19
---

# Thermal Accounting

A-LEMS reports what a goal cost in heat: thermal exposure (TEG), thermal cycling (TCG) and their values per successful goal (TESG, TCSG).
A-LEMS holds no thermal accounting math.
It reads the recorded temperatures and the goal, attempt, pause and idle intervals from the store (read only), hands them to the HeatSpan library, and shows HeatSpan's result as it is.
The same inputs can be exported and replayed with `heatspan report`, which must give the same numbers.

## Overview { #thermal-account-heatspan-v1 }

Two quantities describe the heat a goal puts on the chip.

- **Exposure (TEG, equivalent seconds):** time weighted by the Arrhenius factor $a(T)$, so a second at a high temperature counts more than a second near the baseline.
- **Cycling (TCG, equivalent 10 C cycles):** rainflow counted swings, each weighed by its range.

A-LEMS states these definitions only; the maths (the baseline rule, Z and V with $X(T_b) = Z - a(T_b)\,V$, the conservation of cycling across goals, reset and omitted, and the three views) is HeatSpan's, in its `docs/SCIENCE.md` for the version and parameter hash recorded with every result.

Per successful goal values (TESG, TCSG) divide session totals by verified successes, so failed work is included in the numerator.
A goal is *completed* when the model returned an answer and *verified* when that answer was judged correct; the two are kept apart everywhere, and only verified successes divide.
Goals that failed for infrastructure reasons (api_error, infra_failure, verifier_failure) are unscored.

The method was chosen over energy alone because goals of similar energy can differ in heat: the shape of the trace (how fast and how far the chip rises, how often it swings) is not visible in joules.

## Platform Coverage { #thermal-account-heatspan-v1-platform-coverage }

| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|---|---|---|---|---|---|
| NVIDIA Grace GB10 | aarch64 | te_thermal_samples (7 ACPI zones) and thermal_samples_v2 | hottest zone trace | 0.9 | VERIFIED |
| Apple Silicon (M4) | arm64 | te_sensor_samples die probes named by te_sensor_catalog | hottest die probe trace | 0.7 | VERIFIED |
| Intel x86 | x86_64 | te_thermal_samples (package zone) | hottest zone trace | 0.8 | VERIFIED |
| AMD x86 | x86_64 | te_thermal_samples | hottest zone trace | 0.8 | PENDING |

The trace is the hottest fresh reading per 1 s cell across zones (HeatSpan method `trace.fresh_in_cell_hottest_zone.v1`).
On GB10 both recorders are read: the session recorder and the run recorder, which covers the model run where older session recorders paused.

## Schema { #thermal-account-heatspan-v1-schema }

Inputs (all read only):

| Column | Table | Type | Semantics |
|---|---|---|---|
| timestamp_ns, temp_celsius, zone_id, quality_flag | te_thermal_samples | INTEGER, REAL, INTEGER, TEXT | session recorder zone samples; quality_flag 'VALID' marks usable rows |
| run_id, timestamp_ns, temp_celsius, zone_id, quality_flag | thermal_samples_v2 | INTEGER, INTEGER, REAL, INTEGER, TEXT | run recorder zone samples of each run |
| timestamp_ns, temp_celsius, catalog_id | te_sensor_samples | INTEGER, REAL, TEXT | die probes, used when a platform has no thermal zones |
| start_ns, end_ns, workload_start_ns, workload_end_ns | te_session | INTEGER | thermal session and its workload window |
| median_value | te_idle_window | REAL | loaded idle temperature; shown only, never in the integral |
| goal_id, task_id, goal_type, *_uj | goal_execution | INTEGER, TEXT, INTEGER | goal identity and raw energy fields (exported as stored) |
| outcome, failure_cause, verified_correct | goal_attempt | TEXT, TEXT, INTEGER | attempt verdicts |

Baseline: `baselines` block of `config/thermal_laws.yaml`, one value per machine and era, never per session, by rule `first_E0_pre_window_zone1_median` (the first calibration campaign's pre idle windows, package maximum zone, median over its listed sessions).
GB10 cleaned era: 49.30 C from E0 sessions 15 and 17 to 25; other machines report exposure as `missing_baseline` until they have an E0 campaign. Table and evidence: [Thermal Laws](../reference/thermal-laws.md).

Goal windows hold harness waits: the guard's 30 s `rest_wait` between goals (or the scheduled pause that replaces it) is recorded inside the goal and attempt spans.
The spans are not changed; the goal export and page report the model run seconds (from run_boundary_reads t0 to t1) and the harness wait seconds (goal minus runs) separately.

Outputs (files, not tables): `goals.csv` with one row per goal, `temps.csv` and `windows.csv` in HeatSpan's input form.
Every goal row carries two baseline free numbers, Z (integral of $a(T)$ over valid samples) and V (valid seconds), so exposure at any baseline is $X(T_b) = Z - a(T_b)\,V$.

## Method Provenance { #thermal-account-heatspan-v1-provenance }

| Field | Value |
|---|---|
| method_id | thermal_account_heatspan_v1 |
| layer | application |
| provenance | CALCULATED |
| confidence | 0.85 |
| formula | $X(T_b) = \int (a(T) - a(T_b))\,dt = Z - a(T_b)V$; $C = \sum n\,(R/10)^2,\ R \ge 5$ |
| justification | sensor placement and sample gaps bound the trace; coverage under 0.90 marks a goal unreliable (HeatSpan law A7) |

HeatSpan version, method ids and parameter hash, and the yaml hash of the baseline, are recorded with every result.

## Query Reference { #thermal-account-heatspan-v1-queries }

**Session recorder samples of a session** (all platforms with zones).

```sql
SELECT timestamp_ns, temp_celsius, zone_id, coalesce(quality_flag, 'VALID') = 'VALID'
FROM te_thermal_samples WHERE session_id = :session ORDER BY timestamp_ns;
```

**Run recorder samples of the session's runs** (GB10).

```sql
SELECT timestamp_ns, temp_celsius, zone_id, coalesce(quality_flag, 'VALID') = 'VALID'
FROM thermal_samples_v2 WHERE run_id IN (:runs);
```

Expected: one row per sample, about 19 per second per zone on GB10.

**Coverage of one run by both recorders** (checks that a run has in run samples).

```sql
SELECT zone_id, count(*), round(max(temp_celsius), 1)
FROM thermal_samples_v2 WHERE run_id = :run GROUP BY zone_id;
```

Expected on GB10: seven rows (zones 1 to 7) with the same per zone maximum as te_thermal_samples over the run.

**Loaded idle temperature of a session** (shown only).

```sql
SELECT max(median_value), group_concat(DISTINCT method_id)
FROM te_idle_window WHERE session_id = :session;
```

**Raw energy fields of goals** (exported as stored, in microjoules).

```sql
SELECT goal_id, total_energy_uj, task_energy_uj, wall_energy_uj
FROM goal_execution WHERE goal_id IN (:goals);
```

## Verification { #thermal-account-heatspan-v1-verification }

1. Show a goal and a session.

    ```bash
    alems show thermal --goal 3009
    alems show thermal --session 447
    ```

    The goal report prints `sum of weights ... · TCG goal alone ... · match`: the listed swings are HeatSpan's own count.

2. Replay with HeatSpan (parity).

    ```bash
    alems show thermal --session 447 --export /tmp/t447
    heatspan report --temps /tmp/t447/temps.csv --windows /tmp/t447/windows.csv --session-start 0 --session-end <printed> --baseline-c 49.3
    ```

    Exposure, cycling, TESG and TCSG and the parameter hash must equal the A-LEMS values.

3. Check Z and V. The session report prints exposure at the loaded idle temperature rebuilt from Z and V; it must equal a direct HeatSpan run at that baseline (tested to 1e-9 by `tests/test_thermal_baseline.py`).

## Known Limitations { #thermal-account-heatspan-v1-limitations }

- **Fixed reference**: the baseline is one E0 campaign, not a running value, because later idle windows drift with the room (41.8 to 57.5 C on GB10).
  Workaround: Z and V give exposure at any other stated baseline.
- **Dusty era GB10 sessions**: no baseline is defined before the cooler cleaning, so exposure is `missing_baseline`.
  Workaround: Z and V are still reported, so exposure can be computed at any stated baseline.
- **Machines without a baseline (x86, M4, AMD)**: exposure is `missing_baseline` until a value is set by the same rule as GB10.
  Workaround: cycling, peak, rise and the other entries are unaffected.
- **Recorder pauses**: on macOS and in older GB10 stores the session recorder pauses during model runs; GB10 fills the gap from the run recorder, macOS has no second recorder.
  Workaround: coverage per goal is reported; goals under 0.90 coverage are marked unreliable.
- **Recovery exposure**: not produced by HeatSpan 1.2.
  Workaround: None; accept n/a until HeatSpan provides it.
- **Call, tool and guard rest windows**: not yet mapped from spans, so time between attempts is counted under the goal or pause.
  Workaround: None; accept.
