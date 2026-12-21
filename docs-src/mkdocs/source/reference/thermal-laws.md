# Thermal Laws

Catalog `config/thermal_laws.yaml` (thermal_laws_v1.6), evaluated by `alems validate thermal` and shown by `alems show thermal`.
Trust laws (groups H, T, E) say whether a run's temperature record and its thermal conditions can be trusted; each is one read only SQL returning left and right values, and a NULL on either side means not checked, never a failure.
Accounting laws (A1 to A9) come from HeatSpan with every account and say whether the heat cost adds up.
Ids are permanent plain English names; `spec_id` keeps the short id.
Levels (stop and start temperature, clock floor) come from the run's platform profile, or from the external thermal watchdog's files when given.

## Commands

```
alems validate thermal [--run N | --goal N | --session N | --since T | --last N] [--detail] [--no-accounting] [--store PATH]
alems show thermal --goal N [--html [PATH]] [--theme dark|white] [--store PATH]
alems show thermal --compare A B [--html [PATH]] [--store PATH]
alems show thermal --session N [--view goal|attempt] [--export DIR] [--html [PATH]] [--store PATH]
alems show thermal --run N [...]
```

| Level | Option | Shows |
|---|---|---|
| goal | `--goal N` | that goal only: identity, completed and verified, signature, context, counted swings, attempts, the trust laws of its runs, one line of session context |
| goal | `--compare A B` | two goals side by side on one time axis, signatures with B / A, radar of percentiles |
| session | `--session N` | every goal of the session, trust per run, heat cost, laws |
| session | `--run N` | the session that holds the run |

`--export DIR` writes `goals.csv` (one row per goal), `temps.csv` and `windows.csv`; the last two replay with `heatspan report`.
Every page and output names the store by its sandbox folder only, never by a path, user or host.

## Trust laws

| Id | Spec | Rule | Meaning |
|---|---|---|---|
| recorder_gaps | H1 | largest gap ≤ limit | no gap in the session recording larger than the allowed interval |
| sample_rate | H2 | rate ≈ declared | samples arrive at the declared rate |
| clock_mapping | H3 | offset ≤ limit | recorder time maps onto the run boundary clock |
| clock_step | H3b | no backward step | timestamps never go back |
| spans_tile_session | H4 | spans tile | recorded spans cover the session without overlap |
| no_samples_inside_run | H5 | samples inside every run | the recorder wrote during each run |
| recording_covers_gaps | H6 | gaps covered | gaps between runs are recorded |
| no_gpu_throttle | T1 | throttle time = 0 | no GPU throttle reason counted during the run (NVIDIA counters) |
| gpu_clock_floor | T1b | clock ≥ floor when busy | the GPU clock stays above the floor while utilisation is at least 50 % |
| start_temperature | T2 | start ≤ start level | hottest reading in the last 1 s before the run, if no older than 15 s, is under the start level |
| peak_below_stop | T3 | peak < stop level | the run's peak stays under the stop level |
| components_within_limits | T3b | component ≤ limit | component temperatures within their limits |
| gpu_temperature_margin | T4 | margin ≥ 5 C | GPU temperature margin stays at least 5 C (proposed level) |
| cooldown_reached | T5 | cooled | the session ended cooled down, not timed out |
| no_external_gpu_activity | E1 | no foreign GPU work | no GPU work from processes outside the run |

## Accounting laws (HeatSpan)

| Id | Rule |
|---|---|
| A1 | exposure adds up over the partition |
| A2 | parent = children + time between them |
| A3 | each cycle's shares sum to one |
| A4 | allocated plus residual equals the continuous count |
| A5 | continuous minus goals equals reset plus omitted |
| A6 | samples inside the valid range; peak at least start and end |
| A7 | goal coverage at least 0.90 |
| A8 | per success values are ratios of totals; undefined at zero successes |
| A9 | method ids and parameter hash recorded |

## Baselines

TEG uses one baseline per machine and era, from the `baselines` block of the catalog, never per session.
The session's loaded idle temperature is shown beside it and never enters the integral.

Rule (`first_E0_pre_window_zone1_median`): the machine's first calibration campaign (E0), the `pre` idle window of each of its sessions (model loaded, settled idle), the package maximum zone, median over sessions.
The campaign is an explicit list of session ids; its date range and exp_ids are cross checks only.

Rule: every machine and firmware state takes its baseline from the 25th percentile of its paper store's pre window idle on the package sensor.
GB10 old firmware keeps the approved E0 calibration (49.30), because its paper store 25th percentile (49.8) agrees within 0.5.
The E0 runs of 2026-12-21 on x86 and M4 are not used: each session began seconds after a cooldown that hit its 600 s limit, so the windows were still cooling.

| Machine | Era | Baseline C | Evidence |
|---|---|---|---|
| gb10 | cleaned, old firmware, 2026-11-30 11:15 to 2026-12-15 20:45 UTC | 49.30 | E0 sessions 15 and 17 to 25 (exp_ids 637 to 675), n 10, IQR 48.45 to 51.15, zone 1; session 16 excluded (aborted, no exp_id); its paper store 25th percentile is 49.8 (n 400), within 0.5 |
| gb10 | new firmware, from 2026-12-15 20:45 UTC | 43.60 | 25th percentile of the zone 1 pre window idle, 110 sessions |
| gb10 | dusty, before 2026-11-30 11:15 UTC | none | never pooled with the cleaned era |
| x86-intel | all | 38.00 | 25th percentile of 11 paper3-x86 pre windows, coretemp Package id 0 |
| mac (M4) | all | 39.41 | 25th percentile of 11 paper3-m4 pre windows, hottest PMU tdie |
| generic (AMD and others) | all | none | no platform profile; no AMD store |

On GB10 zone 1 is the hottest zone in every E0 pre window (gap 0.00 C), so the baseline sensor and the exposure integrand sensor agree.

With no baseline, exposure is reported as `missing_baseline`; Z and V are still given, so $X(T_b) = Z - a(T_b)\,V$ at any stated baseline.

### Known limits of the reference

- **Room drift.** The 61 later GB10 calibration sessions (Dec 12 to 17) rest at 41.8 to 57.5 C, following the room; a running or store wide value would track the weather, so the reference is one fixed campaign.
- **Idle windows that are not idle.** Early windows taken just after a load or with carried heat read 55.8 to 76.2 C.
- **Double windows.** Many sessions hold a 162 s and a 732 s window; a store wide median weights them twice. The rule uses one pre window per session.
- **Rising windows.** A pre window whose temperature rises is not idle (heat is still being added) and is excluded with its slope stated; no other slope limit applies, since the GB10 E0 reference itself cools at 0.22 to 0.60 C per minute.
- **macOS idle capture.** Three M4 E0 windows (65.4, 71.5, 66.9 C) rose with no run, request or attempt inside; macOS process and power capture during idle windows is a platform gap, after the paper.
- **Store wide median.** Over all 364 cleaned era windows the median is 50.8 C and over all calibration sessions 51.8 C; neither is the reference.

Method details: [Thermal Accounting](../research/thermal-accounting.md).
