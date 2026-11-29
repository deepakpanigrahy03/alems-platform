# A-LEMS Known Measurement Bugs — tools5 Agent Record
# Status: documented, paper impact assessed, fix assignment noted
# Does NOT affect: attributed_energy_uj, EpG, OOI (primary paper metrics)

---

## Bug 1: perf_reader.stop_process_measurement() re-runs perf

**Location:** core/readers/perf_reader.py lines 210-226
**Root cause:** stop_process_measurement() calls read_counters(duration_ms)
which launches a NEW perf stat --timeout subprocess AFTER the task ends.
It never measured during the task — it measures a fresh window of identical
duration immediately after.
**Effect:** post_task_duration_ns ≈ task_duration_ns (50/50 split artifact).
perf counters reflect post-task idle activity, not task activity.
**Does NOT affect:** attributed_energy_uj, EpG, OOI
**Paper impact:** perf-derived columns (instructions, IPC, cache misses)
are unreliable. Exclude from paper analysis. Note in limitations.
**Fix assignment:** Chunk 12 (perf continuous measurement redesign)
**Fix direction:** start_process_measurement() must launch perf stat -p <pid>
as background process. stop_process_measurement() sends SIGINT and parses
accumulated output. No re-run.

---

## Bug 2: post_task_energy_uj underestimates (consequence of Bug 1)

**Root cause:** Consequence of Bug 1 — post_task window is actually
measuring a second task-duration window, not the true post-task period.
**Does NOT affect:** attributed_energy_uj, EpG, OOI
**Fix assignment:** Chunk 12 (same fix as Bug 1)

---

## Bug 3: rapl_after_task_uj wrong for retry runs

**Location:** core/execution/experiment_runner.py fix_run_with_pretask()
**Root cause:** rapl_after_task in ml_features captures RAPL counter at
end of LAST attempt only. For retry runs the correct rapl_after_task is
the counter after the final attempt, but pre-task boundary is from the
FIRST attempt start. Duration calculation is therefore inflated.
**Does NOT affect:** attributed_energy_uj, EpG, OOI
**Paper impact:** pre_task_energy_uj and post_task_energy_uj may be
inflated for retry runs. Granular per-attempt timing is in goal_attempt
(started_at/finished_at). Use goal_attempt for retry timing analysis.
**Fix assignment:** 8.5-C-pre agent (retry boundary redesign)

---

## Bug 6: duration_ns captures only winning attempt timing

**Location:** core/database/sqlite_adapter.py line 709
**Root cause:** runs.duration_ns = ev.get("duration_ns") from the single
winning result dict. For retry runs the total wall-clock duration spans
all attempts but duration_ns only reflects the winner.
**Does NOT affect:** EpG, OOI — energy is summed correctly across attempts
**Fix direction:** Sum all attempt duration_ns values. Store as
total_duration_ns. Granular per-attempt timing in goal_attempt table.
**Fix assignment:** 8.5-C-pre agent

---

## Bug 7: orchestration_events only logs phases for winning attempt

**Location:** core/execution/harness.py lines 1582-1590
**Root cause:** Harness collects orchestration_events only from winning
agentic result. Retry attempt phase events are discarded.
**Paper impact:** For retry runs, orchestration gap decomposition is
incomplete. Retry coordination overhead appears as unattributed gap
rather than explicit retry+coordination phases.
**Fix direction:** Collect orchestration_events per attempt in
goal_attempt context. ETL aggregates across all attempts per goal_id.
**Fix assignment:** 8.5-C-pre agent

---

## Bug 4: framework_overhead_energy_uj wrong in failure_injection runs

**Real values (from clean normal comparison runs):**
  agentic: ~1.1%   → use macro \overheadPctAgClean
  linear:  ~2.12%  → use macro \overheadPctLinClean
**Paper impact:** Use clean normal run values only. Exclude
failure_injection runs from framework_overhead analysis.
**Fix:** Display label corrected in validate_energy_chain.py (Task 3).
Column name unchanged (SC-5 backward compat).

---

## Paper Limitations Section Text

"Perf-derived instruction and cache metrics (Bug 1) reflect post-task
idle activity and are excluded from analysis. Per-attempt duration
attribution for retry runs (Bugs 3, 6) uses goal_attempt timestamps
rather than runs.duration_ns. Orchestration phase decomposition for
retry runs (Bug 7) reflects winning attempt phases only; retry
coordination overhead is accounted in retry_energy_uj via goal_attempt
aggregation. None of these bugs affect attributed_energy_uj, EpG, or OOI."

## Bug 9: planning_energy_uj = 0 for agentic runs

**Severity:** LOW — D2 validator warns but doesn't fail
**Impact:** planning phase energy unattributed. Absorbed into baseline or lost.
**Root cause:** Planning phase completes before RAPL sampling window captures it.
orchestration_events.event_energy_uj = NULL for planning events — ETL sets
attributed_energy_uj = 0 when source is NULL.
**Evidence:** exp_id=990 run_id=4507: planning event energy_uj=NULL, attributed=0
**Fix assignment:** Instrumentation chunk — add explicit RAPL snapshot at planning phase start/end boundary
**Paper impact:** D2 phase partition cannot be verified for planning component.
Document as known limitation: "Planning phase energy (<5% of total) not separately attributed."
**Workaround:** None. execution + synthesis phases correctly attributed.

## Bug: thermal zone discovery sorts as text
core/thermal/thermal_discovery.py line 83 sorts thermal_zone* folders as text (thermal_zone10 before thermal_zone2) while its docstring says "sorted by zone_index". read_all_thermal() names duplicate zones in zone_id order; insert_thermal_samples_v2() maps them back in zone_index order.
**Impact:** none on NVIDIA Grace GB10 (7 zones, single digit). On a machine with 10 or more zones of one type, readings are written to the wrong zone.
**Fix:** numeric sort in discovery; sort by zone_index in read_all_thermal(). Same class as the ARM reader zone sort fix.

## Bug: run_queue_length is an instant snapshot
scheduler_monitor.read_loadavg() documents "Run Queue Length (approximated by the 1-minute load average)" but the run value uses the instantaneous runnable count from /proc/loadavg, which flips between 0 and 1 between identical runs (observed 2026-11-18, 9 runs).
**Impact:** the column has no useful resolution per run.
**Fix:** use load1 as documented, or record the runnable count over the run.

## Pre-existing failures confirmed on main (2026-11-18)
Same result on main (54bb47d) and on the thermal sampling branch, same task: test_runs_regression_extended.sh fails energy_measurement_mode (spbm_pkg_v1, expected MEASURED), phase accounting closure, tcp_retransmits NULL; test_exp_integrity.py fails retry_policy (expected 4 rows, got 3) and warns etl_queue (entries never processed in a dev store), D4 delta, D2 conservation.

## Migrate splitter cut trigger bodies (fixed)
`scripts/tools/alems_migrate.py` split every migration at each unquoted `;`, breaking any `CREATE TRIGGER ... BEGIN ...; END;` (first trigger migration, v123, would have failed). Fixed: split only where `sqlite3.complete_statement()` reports a complete statement. Proof: all 86 existing migration files (301 statements) split identically to before.

## Agent spans cannot be aligned with samples or recording spans
`SpanWriter.open_span/close_span/add_placement` stamp `time.perf_counter_ns()`, a per-process counter with an arbitrary origin, while samples use wall-clock `timestamp_ns`. Agent span times cannot be compared with samples, with other processes or with recording spans. Also: `span_builder._build` writes `socket.gethostname()` as the placement node (hostname rule) and always writes a single `attempt:1`, whatever the retries. Found 2026-11-18; owner: span builder. Not changed.

## Migrate --plan does not list extension migrations
`alems dev migrate --plan` printed "Total: 0 migrations to apply" while `thermal_exposure/e003` was pending; `--run` then applied it ("1 extension"). `cmd_plan` does not call `_get_pending_extension_migrations()`, so the plan step cannot show extension changes. Found 2026-11-20; owner: migrate tool. Not changed (IMP-MIGRATE-01).

## SoC zone resolution in the GB10 machine profile was 100 times too fine (fixed)
`gpu_soc_a.yaml` declared `nominal_resolution_c: 0.001` for the 7 ACPI zones. The sensors report millidegrees in steps of 100: the smallest step between stored values is 0.1 C in all 7 zones and raw sysfs reads end in 00. Effect: the idle stability rule's resolution floor was 100 times too lenient (a flat 0.1 C-step trace could pass as stable). Fixed to 0.1 C, profile reloaded. Found 2026-11-20 in an idle recording.

## Readers return 0.0 for a missing package temperature
`ARMThermalReader.read_temperatures()` and `IOKitThermalReader.read_temperatures()` return `package_celsius: 0.0` (and gpu/pch 0.0) when no value exists; `ThermalReaderV2.read_all_zones()` stores `temp_celsius: 0.0` on MISSING / READ_FAILED rows. Violates MIC-1 (missing is NULL). The new catalog methods return None; the existing run-path methods are unchanged pending approval. Found 2026-11-20.

## SDK version reported twice
alems-sdk package metadata is the SDK version (now 1.1.0); `alems_sdk.version.SDK_VERSION` still says 0.9.0 and is not exported from the package, so `alems dev status` shows "constant None". Not changed: plugin sdk_range checks may read the constant. Found 2026-11-20.

## Method doc entries outside the methods map (fixed)
The continuous-recording and recording-span entries, and the idle and sensor-resolution entries added after them, were appended to config/methodology_docs.yaml at the top level instead of under `methods:`. validate_methodology_refs.py walks only `methods:`, so their doc anchors were never validated (count stayed at 95). Re-indented under `methods:`; validator now covers all 103 entries. Found 2026-11-20.

## Mac thermal reader availability depended on the battery only (fixed)
`IOKitThermalReader.is_available()` returned the battery check, so a Mac without a battery (Mac mini) reported the reader unavailable although its die-sensor helper worked. No run code reads this flag (runs use `available_sensors`, filled when the helper exists); sensor discovery did, and listed no Mac sensors. Now: battery or helper. Separately, the helper had never been built on the test Mac mini, so its runs recorded no temperature; install step 4d now builds it. Found 2026-11-20.

## Store connection refused across threads (fixed)
One SQLite connection per store per process was shared by every open writer; a second thread borrowing it was refused ("SQLite objects created in a thread can only be used in that same thread"), seen on recorder sample and clock-anchor writes and guard store writes. Rows were kept and retried except clock anchors (one lost in an 835 s session). Fixed: still one connection per store; another thread waits for its turn (bounded, then WriterError) instead of borrowing it; refused clock anchors are kept and written with the next anchor. Found 2026-11-26.

## Integrity check ran before the recording closed (fixed)
The automatic integrity check ran at the end of the run while the recording (closed at exit) was still in its cooling tail, so the open workload span failed the span check; a rerun after close passed. Fixed: the run closes the recording before the safety close and the integrity check. Found 2026-11-26.

## Remote-named provider pointing at this machine passed preflight (fixed)
A `*_remote` provider whose address is this machine passed preflight ("all checks passed") and then failed with a traceback when the executor was built. Fixed: preflight stops it with one message; a refused executor build is one error line. Found 2026-11-25.

## Relative profile paths failed in alems thermal run (fixed)
The launcher changes to the engine folder before running, so a relative `--profile` path was resolved there. Fixed: the launcher passes the caller's folder and relative paths are resolved against it. Found 2026-11-26.

## Streamed replies always labelled finish_reason stop (open)
The OpenAI-compatible adapter rebuilds a streamed reply with `finish_reason` fixed to `stop`, so an answer cut off at `max_tokens` is labelled as stopping naturally. Nothing stored depends on it today; the calibration analysis checks length from `completion_tokens` instead. Found 2026-11-29.
