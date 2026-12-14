# GPU Energy Measurement Methodology

!!! warning "Updated rules (2026-11-30)"
    Task energy now follows the [Task Energy Standard](../research/task-energy-standard.md) (task_energy_v1): SoC and wall energy over the task
    window, gross and marginal, split into CPU, GPU and rest of SoC. Attributed energy is the agent&#39;s CPU
    overhead and splits the CPU meters&#39; dynamic energy, not the package&#39;s. Goal and attempt energy are
    refreshed from their runs after attribution. Checks: [Energy Laws](../reference/energy-laws.md). Statements below that differ are
    superseded until this page is rewritten.



---

## Overview

A-LEMS measures GPU energy alongside CPU energy to produce a complete system
energy picture for agentic AI workloads. GPU energy is collected at 10 Hz via
a backend-abstracted `GPUCollector` that automatically selects the appropriate
measurement source for each platform.

GPU and CPU energy are **disjoint physical quantities** — no conservation
relationship exists between them. Each domain has its own attribution chain
and its own conservation invariants (D5–D8 for GPU, D1–D4 for CPU).

---

## Physical Model

On Intel x86 platforms, the package energy domain decomposes as:

```
PKG = core + uncore + remainder
```

Where:
- `core` — CPU cores (measured via intel-rapl:0:0)
- `uncore` — L3 cache and ring bus (measured via intel-rapl:0:1, named "uncore" in sysfs)
- `remainder` — everything else (~36% of PKG on UBUNTU2505 i7-1165G7)

**Critical:** `intel-rapl:0:1` sysfs domain is named "uncore" but refers to the
L3/ring bus, NOT the GPU. GPU energy is NOT available via sysfs powercap on
Intel Tiger Lake. It must be read via MSR 0x641 (MSR_PP1_ENERGY_STATUS).

GPU is a sub-component of `remainder`:

```
PKG >= core + GPU    (D4-extended invariant — always holds)
GPU ⊂ remainder      (GPU never overlaps core or uncore)
```

---

## Per-Platform Backend Matrix

| Platform | Hardware | Backend | Energy Source | Confidence |
|----------|----------|---------|---------------|-----------|
| UBUNTU2505 | Intel i7-1165G7 + Iris Xe | `msr_pp1` | MSR 0x641 | 1.0 |
| GN100 | NVIDIA GB10 Superchip (ARM) | `dcgm` | DCGM field 156 | 1.0 |
| Alex machine | AMD Ryzen + RTX 2070 Super | `nvml` | NVML totalEnergyConsumption | 1.0 |
| Stephen M1 | Apple M1 Pro | `iokit` | powermetrics gpu_power | 0.90 |
| AMD GPU (future) | AMD discrete | `rocm_smi` | rsmi_dev_energy_count_get | 0.85 |
| Unknown | Any | `none` | Not available | N/A |

Backend detection runs once at `GPUCollector.__init__()`. Detection order:
DCGM → NVML → MSR PP1 → ROCm → IOKit → None. First available wins.
The `source` column in `gpu_samples` records which backend produced each sample.

---

## MSR PP1 Backend (UBUNTU2505)

**MSR address:** 0x641 (MSR_PP1_ENERGY_STATUS)

**Energy unit:** 61.0352 µJ per LSB

Derived from MSR 0x606 (MSR_RAPL_POWER_UNIT) bits[12:8] = 14:

```
energy_unit = 2^(-14) J = 61.0352 µJ/LSB
```

**Verification:**
```bash
~/mydrive/alems-platform/core/msr_helper/msr_read 0 0x641
# Returns raw counter, e.g. 123689383
# Idle GPU: ~50 mW (0.10 J over 2 seconds)
```

Cross-validated against `perf stat -e power/energy-gpu/` with 7% agreement.
No sudo required on UBUNTU2505 (msr module loaded, group permissions set).

**Limitation:** MSR PP1 exposes energy only. No utilization, clock, memory,
or temperature signals via this backend. Those `gpu_samples` columns are NULL
for `source = 'msr_pp1'`.

---

## DCGM Backend (GN100)

**DCGM field:** 156 (DCGM_FI_DEV_TOTAL_ENERGY_CONSUMPTION)

Cumulative mJ counter. Validated on GN100 GB10 Superchip with
`spark_hwmon` driver loaded (45/45 DSM offsets confirmed).

RAPL does not exist on the GB10 ARM platform. DCGM is the only validated
GPU energy path on DGX/HGX systems. This is a vendor product decision,
not a hardware limitation (documented in LOCO Workshop paper arXiv:2605.27599).

---

## NVML Backend (NVIDIA Discrete GPUs)

**NVML function:** `nvmlDeviceGetTotalEnergyConsumption()`

Returns cumulative mJ counter. Converted to µJ for consistency with all
other A-LEMS energy columns.

Fallback for older drivers: `nvmlDeviceGetPowerUsage()` returns instantaneous
mW. GPUCollector integrates power × Δt. Confidence drops to 0.85 for
power-integration fallback (method_id: `nvml_power_integration_v1`).

Additional signals available via NVML: utilization, SM clock, memory clock,
memory used, temperature. All populated in `gpu_samples` signal columns.

---

## Sampling Architecture

`GPUCollector` runs in a background daemon thread at **10 Hz** alongside the
existing `HighFrequencySampler` (RAPL at 100 Hz). Rate rationale:

- NVML caps at ~50 Hz; 10 Hz balances detail vs collector overhead
- Matches `cpu_samples` and `interrupt_samples` rate
- Provides sufficient temporal resolution for phase alignment with
  `orchestration_events` phase boundaries (D8 proxy method)

**Queue policy:** oldest-drop (same as `HighFrequencySampler`). Queue size
2000 samples = ~3.3 minutes at 10 Hz before drop occurs.

**Counter wraparound:** MSR 0x641 is a 32-bit counter. Wraparound detected
by negative delta — sample skipped, warning logged, previous state updated.
At 61.0352 µJ/LSB and 50 mW idle, wraparound occurs after ~72 hours of
continuous measurement. Not a practical concern for A-LEMS run durations.

---

## DCGM Readiness and Shared Window Coverage { #dcgm-shared-window-coverage-v1 }

### Overview
GPU energy from DCGM field 156 is only as good as its coverage of the run.
Three rules protect it.
The sampler waits for a first valid field 156 reading (blank values occur until the field watch delivers its first sample) before the energy window opens, and that reading becomes the baseline of the first delta.
The sample buffer is unbounded, so long runs keep every sample.
When the sampler stops it takes one final reading, so the interval after the last tick is kept.
Each run gets a coverage record in `energy_validation_dcgm_coverage`.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|---|---|---|---|---|---|
| NVIDIA Grace GB10 (GN100) | aarch64 | DCGM field 156 | GPU energy coverage | 0.95 | VERIFIED |
| NVIDIA discrete GPUs (NVML) | x86_64 | NVML energy counter | GPU energy coverage | 0.95 | PENDING |
| Intel, AMD, Apple | any | other GPU backends | same record when a backend is available | 0.95 | PENDING |

### Schema
| Column | Type | Meaning |
|---|---|---|
| run_id | INTEGER | run, primary key |
| source | TEXT | GPU backend (dcgm) |
| ready_status | TEXT | ready, timeout or unavailable |
| ready_wait_ms | REAL | time spent waiting for the first valid reading |
| sampler_start_utc_ns | INTEGER | sampler start, wall clock epoch ns |
| first_valid_utc_ns, last_valid_utc_ns | INTEGER | span of valid samples, wall clock epoch ns |
| first_valid_mono_ns, last_valid_mono_ns | INTEGER | same span on the monotonic clock (alignment only) |
| row_count | INTEGER | stored gpu_samples rows |
| interior_gaps_gt_300ms | INTEGER | consecutive sample ends more than 300 ms apart |
| max_gap_ms | REAL | largest such distance |
| shared_window_coverage | REAL | share of the run window covered, NULL when not computable |
| coverage_null_reason | TEXT | readiness_timeout, run_window_unknown or no_valid_samples |
| cap_detected | INTEGER | 1 if any sample was dropped (only possible through a regression) |

### Method Provenance
Method `dcgm_shared_window_coverage_v1`, CALCULATED, layer silicon, confidence 0.95.

$$C = \frac{\min(t_{last}, t_{end}) - \max(t_{first}, t_{start})}{t_{end} - t_{start}}$$

Confidence 0.95, not 1.0: the record proves which interval DCGM samples span, not how often the underlying counter updates; row cadence (10 Hz) is not the counter's value change rate, which is measured separately.
The run window end is stamped after measurement teardown, about 100 to 200 ms after the GPU sampler stops, so coverage is slightly below 1.0 even when no data is lost (under 0.1% for runs of 250 s or more).
To reach 1.0 the window end would be stamped when the samplers stop.

### Query Reference
**Runs whose GPU energy coverage is below 0.99 or not computable.** Applies to every platform with a GPU energy backend; typical coverage on GB10 is 0.991 to 0.999.
```sql
SELECT run_id, ready_status, row_count, interior_gaps_gt_300ms,
       ROUND(shared_window_coverage, 4) AS coverage, coverage_null_reason
FROM energy_validation_dcgm_coverage
WHERE shared_window_coverage IS NULL OR shared_window_coverage < 0.99
ORDER BY run_id;
```
**Where a gap over 300 ms occurred in one run, and whether its energy was kept** (replace 6 with a run id). A gap whose `interval_ms` equals `gap_ms` with positive energy is a late tick whose energy is kept.
```sql
WITH g AS (SELECT sample_end_ns, interval_ns, energy_uj,
                  LAG(sample_end_ns) OVER (ORDER BY sample_end_ns) AS prev_end
           FROM gpu_samples WHERE run_id = 6)
SELECT ROUND((sample_end_ns - prev_end) / 1e6, 1) AS gap_ms,
       ROUND(interval_ns / 1e6, 1) AS interval_ms, energy_uj
FROM g WHERE sample_end_ns - prev_end > 300000000;
```

### Verification
1. Run one goal of 250 s or more.
2. Check that `row_count` is above 2,000 (a capped buffer stops at 2,000 at 10 Hz), `shared_window_coverage` is 0.99 or more and `cap_detected` is 0.
3. Run `python scripts/test_exp_integrity.py --latest` and confirm the dcgm_coverage check passes.

Example output from NVIDIA Grace GB10 platform: a 419.9 s run stored 4,198 rows with coverage 0.9994, no cap, and one late tick of 522.8 ms whose energy was kept.

### Known Limitations
- **Counter update rate**: the record does not measure how often field 156 changes value. Workaround: measure update behaviour separately (value change intervals at idle and load).
- **Run window end**: stamped after teardown, so coverage under 1.0 does not by itself mean lost data. Workaround: use the gap query and `cap_detected` to tell lost data from window length.
- **Historical stores**: runs recorded before this record existed have no row; their coverage must be computed from `gpu_samples` and `runs` directly. Workaround: shared window comparisons only.

## gpu_samples Table

```sql
CREATE TABLE gpu_samples (
    sample_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           INTEGER NOT NULL REFERENCES runs(run_id),
    gpu_index        INTEGER NOT NULL DEFAULT 0,  -- 0-based, multi-GPU support
    sample_start_ns  BIGINT NOT NULL,
    sample_end_ns    BIGINT NOT NULL,
    interval_ns      BIGINT NOT NULL,
    energy_start_uj  BIGINT,   -- cumulative counter at sample start
    energy_end_uj    BIGINT,   -- cumulative counter at sample end
    energy_uj        BIGINT,   -- delta (denorm for query speed)
    power_mw         INTEGER,  -- instantaneous power (NVML fallback / IOKit)
    util_gpu_pct     REAL,     -- NULL for msr_pp1 backend
    util_mem_pct     REAL,     -- NULL for msr_pp1 backend
    sm_clock_mhz     INTEGER,  -- NULL for msr_pp1 backend
    mem_clock_mhz    INTEGER,  -- NULL for msr_pp1 backend
    mem_used_mb      INTEGER,  -- NULL for msr_pp1 backend
    temperature_c    INTEGER,  -- NULL for msr_pp1 backend
    source           TEXT NOT NULL  -- backend identifier
);
```

---

## gpu_config Table

One row per physical GPU per machine. Populated by `scripts/detect_gpu.py`.

```sql
CREATE TABLE gpu_config (
    gpu_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    gpu_index         INTEGER NOT NULL DEFAULT 0,
    vendor            TEXT NOT NULL,   -- 'intel'|'nvidia'|'amd'|'apple'
    model             TEXT NOT NULL,
    driver_version    TEXT,
    cuda_version      TEXT,
    rocm_version      TEXT,
    vbios_version     TEXT,
    pci_id            TEXT,
    memory_total_mb   INTEGER,
    energy_supported  INTEGER NOT NULL DEFAULT 0,
    backend           TEXT,
    gpu_hash          TEXT NOT NULL,   -- SHA256(model||pci_id||driver_version)
    created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(gpu_index, gpu_hash)
);
```

`gpu_hash` tracks hardware identity across driver upgrades. A new row is
inserted when `gpu_hash` changes (driver or VBIOS update detected).

---

## Attribution Method

`runs.gpu_attribution_method` records how `gpu_dynamic_energy_uj` was computed:

| Value | Meaning | When used |
|-------|---------|-----------|
| `exclusive` | Workload had exclusive GPU use | All current A-LEMS experiments (single-process) |
| `utilization` | GPU shared between processes | Future multi-tenant work |
| `none` | GPU not used or counters unavailable | NoneBackend or no GPU |

**B-decision:** `gpu_dynamic_energy_uj` is the canonical attributed GPU energy
metric. The canonical column is `gpu_dynamic_energy_uj` — equivalent in definition to `gpu_attributed_energy_uj`.
No separate column needed — the equation is the same:

```
E_gpu,dynamic = E_gpu,total - E_gpu,baseline
```

---

## Conservation Invariants

GPU conservation is independent from CPU conservation. Each domain has its
own invariant chain.

### D4-Extended (cross-domain sanity check)
```
core_energy_uj + gpu_total_energy_uj <= pkg_energy_uj
```
GPU is in PKG remainder, so sum of core + GPU can never exceed PKG.
Zero violations expected. Validated by `validate_energy_chain.py --check d4-extended`.

### D5 — GPU AXIS 1A (sample coverage)
```
SUM(gpu_samples.energy_uj) ≈ gpu_total_energy_uj    (tolerance: 1%)
```
Validates that per-sample sum matches the scalar total stored on `runs`.

### D6 — GPU AXIS 1B (attribution closure)
```
gpu_total_energy_uj = gpu_dynamic_energy_uj + gpu_baseline_energy_uj
```
Exact by construction. Tolerance: 1 mJ for floating-point rounding.

### D7 — GPU AXIS 2A (functional projection, exact)
```
gpu_dynamic_energy_uj = gpu_llm_compute_energy_uj + gpu_orchestration_energy_uj
```
Exact by construction — remainder assigned to `gpu_llm_compute_energy_uj`.

### D8 — GPU AXIS 2B (phase projection, exact)
```
gpu_dynamic_energy_uj = gpu_phase_planning_uj + gpu_phase_execution_uj
                      + gpu_phase_synthesis_uj + gpu_phase_inter_uj
```
Exact by construction — remainder assigned to `gpu_phase_inter_uj`.

---

## Total System Energy

```sql
CREATE VIEW total_system_energy AS
SELECT
    run_id,
    attributed_energy_uj                              AS cpu_attributed_uj,
    COALESCE(gpu_dynamic_energy_uj, 0)                AS gpu_attributed_uj,
    attributed_energy_uj
        + COALESCE(gpu_dynamic_energy_uj, 0)          AS total_attributed_uj,
    gpu_attribution_method,
    gpu_count
FROM runs;
```

`total_attributed_uj` is the headline number for cross-platform comparison.
Confidence inherits the minimum of CPU and GPU confidence for the run.

---

## EpG Extensions

Three EpG variants on `goal_execution`:

| Column | Definition |
|--------|-----------|
| `successful_energy_uj` | Existing CPU EpG (unchanged) |
| `gpu_total_energy_uj` | GPU energy summed across goal attempts |
| `EpG_total` | `(successful_energy_uj + gpu_total_energy_uj) / successful_goals` |

`EpG_total` is the cross-platform headline metric. Computed by
`goal_execution_etl.py` extension (planned).

---

## run_quality GPU Validity

```sql
ALTER TABLE run_quality ADD COLUMN gpu_valid INTEGER DEFAULT 1;
ALTER TABLE run_quality ADD COLUMN gpu_rejection_reason TEXT;
```

| Rejection reason | Meaning |
|-----------------|---------|
| `counter_unavailable` | Driver does not expose energy counters |
| `sample_coverage_below_95pct` | gpu_samples cover < 95% of run duration |
| `temperature_throttle_detected` | GPU thermal throttling mid-run |
| `clock_change_mid_run` | DVFS event invalidates energy comparison |

---

## Method Registry

| method_id | Type | Confidence | Backend |
|-----------|------|-----------|---------|
| `gpu_rapl_pp1_v1` | MEASURED | 1.0 | MSR PP1 |
| `gpu_dynamic_baseline_v1` | CALCULATED | 0.90 | All backends |
| `gpu_attribution_exclusive_v1` | CALCULATED | 1.0 | All backends |
| `gpu_baseline_2sigma_v1` | MEASURED | 1.0 | All backends |
| `gpu_phase_alignment_v1` | INFERRED | 0.70 | All backends |
| `nvml_total_energy_v1` | MEASURED | 1.0 | NVML |
| `nvml_power_integration_v1` | MEASURED | 0.85 | NVML fallback |
| `dcgm_energy_v1` | MEASURED | 1.0 | DCGM |
| `iokit_gpu_energy_v1` | MEASURED | 0.90 | IOKit |
| `rocm_smi_energy_v1` | MEASURED | 0.85 | ROCm |---

## GPU Power and Memory Signals { #dcgm-power-fb-v1 }

### Overview
Each GPU sample row carries the board power and the GPU memory in use, next to the energy counter.
Power is a second view of the GPU next to the energy counter, never added to energy totals.
Before schema version 140 neither value was read, so `gpu_samples.power_mw` and `mem_used_mb` are NULL on older runs.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| NVIDIA Grace GB10 | aarch64 | DCGM fields 155, 252; NVML process list | GPU | 0.95 | VERIFIED |
| NVIDIA discrete GPU | x86_64 | NVML power, memory info | GPU | 0.95 | PENDING |
| Apple M1 Pro | arm64 | not read | GPU | n/a | NOT_SUPPORTED |

### Schema
| Column | Type | Meaning |
|---|---|---|
| gpu_samples.power_mw | INTEGER | board power in mW at the sample (DCGM field 155 W x 1000, or NVML power) |
| gpu_samples.mem_used_mb | INTEGER | GPU memory in use, MB (framebuffer counter, or the process sum on unified memory) |

### Method Provenance
method_id `dcgm_power_fb_v1`, MEASURED, layer silicon, confidence 0.95.
Confidence is not 1.0 because the power field is the driver's averaged reading, not an instantaneous value, so a sample can lag a load step by up to one driver averaging period; energy is unaffected (it comes from the counter).

### Query Reference
**Mean GPU power and memory per run**: answers what the GPU drew and held during each run.
Applies to NVIDIA platforms. Expected output: one row per run; idle near 10 W on the GB10.
```sql
SELECT run_id, ROUND(AVG(power_mw) / 1000.0, 2) AS gpu_w, MAX(mem_used_mb) AS mem_mb
FROM gpu_samples GROUP BY run_id ORDER BY run_id DESC LIMIT 20;
```

### Verification
```bash
python3 -c "from core.readers.gpu_collector import DCGMBackend; d = DCGMBackend(); print(d.read_signals(0)); d.cleanup()"
```

### Known Limitations
- **Unified memory**: the GB10 has no framebuffer counter; memory is the sum over processes holding the GPU. Workaround: see GPU Process Memory.
- **Older runs**: power and memory are NULL before schema version 140. Workaround: None, accept NULL.

## GPU Process Memory { #gpu-process-mem-v1 }

### Overview
On unified memory the GPU memory in use is the sum of `usedGpuMemory` over the compute and graphics processes holding the GPU (NVML).
It is read at most once per second, so a 10 Hz sampler repeats the last value within a second.
0 means no process holds the GPU; NULL means NVML could not tell.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| NVIDIA Grace GB10 | aarch64 | NVML running processes | GPU | 0.9 | VERIFIED |
| NVIDIA discrete GPU | x86_64 | NVML running processes (fallback only) | GPU | 0.9 | PENDING |

### Schema
| Table | Meaning |
|---|---|
| gpu_samples.mem_used_mb | the process sum when no framebuffer counter exists |
| gpu_process_samples | one row per process per reading: pid, process name, memory in use, compute or graphics (schema version 140) |

### Method Provenance
method_id `gpu_process_mem_v1`, MEASURED, layer os, confidence 0.9.
Confidence is not 1.0 because processes in another container namespace may be invisible to NVML, and the one second cache can miss a process that held the GPU for less than a second.

### Query Reference
**Processes that held the GPU during a run**: answers which programs used the GPU in a measurement window.
```sql
SELECT run_id, pid, process_name, MAX(used_mem_mb) AS mem_mb, COUNT(*) AS readings
FROM gpu_process_samples GROUP BY run_id, pid ORDER BY run_id DESC LIMIT 20;
```

### Verification
```bash
python3 -c "from core.readers.gpu_collector import _process_mem_mb; print(_process_mem_mb(0))"
```

### Known Limitations
- **Namespaces**: processes in another PID namespace may be missing. Workaround: run measurement on the host namespace.
- **Short holders**: a process holding the GPU for under one second may be missed. Workaround: None, accept the gap.

## LLM Engine Timings { #llm-engine-timings-v1 }

### Overview
Some serving engines report their own per response timings.
llama-server returns a `timings` object with each response; it is stored under engine neutral names so other engines can fill the same columns later.
The client side values (ttft_ms, tpot_ms) stay as they are; engine timings are a second view from inside the server.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| NVIDIA Grace GB10 | aarch64 | llama-server timings | SERVING | 0.95 | PENDING |
| Intel i7-1165G7 | x86_64 | llama-server timings | SERVING | 0.95 | PLANNED |
| Apple M1 Pro | arm64 | llama-server timings | SERVING | 0.95 | PLANNED |

### Schema
| Column (llm_interactions) | llama-server field | Meaning |
|---|---|---|
| prompt_cached_tokens | cache_n | prompt tokens served from the KV cache |
| prompt_eval_tokens | prompt_n | prompt tokens evaluated |
| prompt_eval_ms | prompt_ms | prompt evaluation time |
| decode_ms | predicted_ms | generation time |
| decode_tok_s | predicted_per_second | generation rate |
| engine_timings_json | the whole object | raw, for fields not mapped |

### Method Provenance
method_id `llm_engine_timings_v1`, MEASURED, layer application, confidence 0.95.
Confidence is not 1.0 because the server times its own work and excludes HTTP and queueing time, so engine time is shorter than the client's; the two are reported apart, never mixed.

### Query Reference
**Prompt cache use per run**: answers how much of each prompt the server served from cache.
```sql
SELECT run_id, SUM(prompt_cached_tokens) AS cached, SUM(prompt_eval_tokens) AS evaluated,
       ROUND(AVG(decode_tok_s), 1) AS decode_tok_s
FROM llm_interactions WHERE engine_timings_json IS NOT NULL GROUP BY run_id;
```

### Verification
After a llama-server run: `SELECT COUNT(*) FROM llm_interactions WHERE engine_timings_json IS NOT NULL;` returns the number of calls.

### Known Limitations
- **Engines without timings**: vLLM and SGLang return no per response timings; the columns stay NULL. Workaround: client side ttft_ms and tpot_ms.
- **Streaming only**: the timings are read from the final stream chunk; a fallback to a non streamed reply stores none. Workaround: None, accept NULL.


## Serving Engine Telemetry

GPU energy measurement tells you how much power the GPU drew during a
run.
Serving engine telemetry tells you what the engine was doing during
that same window — KV cache state, request queue depth, token
throughput.
The two measurement streams are complementary and stored separately.

GPU energy rows land in `energy_samples` and `gpu_samples`.
Serving engine telemetry rows land in `serving_runtime_snapshots`.
Both are keyed by `run_id` and `attempt_id` so they can be joined for
per-run analysis.

### What is measured

Each snapshot captures two logical groups:

**KV cache state** — sampled at the adapter polling interval:

kv_capacity_tokens — total KV cache capacity in tokens
kv_occupied_tokens — tokens currently occupying the cache
kv_occupancy_fraction — occupied / capacity
kv_hit_rate_aggregate — fraction of requests served from cache
kv_num_evictions — evictions since server start


**Queue state** — sampled at the same interval:

queue_active — requests currently being processed
queue_waiting — requests waiting for a free slot
queue_completed — total requests completed since server start
queue_rejected — requests rejected due to queue overflow


### Telemetry availability by engine

| Engine | KV cache | Queue | Source |
|---|---|---|---|
| vLLM | Yes | Yes | GET /metrics (Prometheus) |
| SGLang | Yes | Yes | GET /metrics (Prometheus) |
| llama-server C++ | Yes | Partial | GET /metrics (Prometheus) |
| llama-cpp-python | No | No | /metrics returns 404 |
| Colibri | No | Yes | GET /health (JSON) |
| TRT-LLM | Yes | Yes | GET /prometheus/metrics |

Availability is discovered dynamically at adapter startup — never
assumed from engine type.
If `/metrics` returns 404, both groups are set to unavailable and no
rows are written.
This is correct behavior, not an error.

### Metric name differences across engines

SGLang 0.5.20 uses non-standard metric names that differ from the
Prometheus exposition format vLLM uses.
The adapter maps them explicitly:

sglang:cache_hit_rate → kv_hit_rate_aggregate
sglang:token_usage → kv_occupancy_fraction
sglang:num_running_reqs → queue_active
sglang:num_waiting_reqs → queue_waiting
sglang:num_requests_total → queue_completed


These mappings are inside `alems-plugin-sglang` and are versioned with
the plugin.
When SGLang changes metric names in a future release, only the plugin
needs updating — core schema is unchanged.

### Joining energy and telemetry

```sql
SELECT
  e.run_id,
  e.total_energy_uj,
  s.kv_hit_rate_aggregate,
  s.queue_completed,
  s.tokens_per_second
FROM runs e
JOIN serving_runtime_snapshots s
  ON e.run_id = s.run_id
WHERE e.provider = 'vllm_remote'
ORDER BY e.created_at DESC
LIMIT 20;
```

A high `kv_hit_rate_aggregate` with low `total_energy_uj` confirms the
cache was warm — the engine served tokens from memory rather than
recomputing attention.
A low hit rate with high energy is the cold-cache penalty that
researchers should control for across experiment repetitions.

---

## Limitations

1. **MSR PP1 no signals:** `source='msr_pp1'` samples have NULL for all
   signal columns (util, clocks, memory, temperature). Only energy_uj populated.

2. **Phase alignment proxy:** GPU phase energy (D8) is estimated from CPU
   phase fractions, not directly observed. Confidence 0.70. Will improve when
   NVML/DCGM signal columns enable direct GPU phase boundary detection.

3. **GN100 RAPL absent:** No RAPL equivalent on GB10 ARM platform. DCGM is
   the only path. This is a vendor product decision documented in
   arXiv:2605.27599 "The Energy Blind Spot."

4. **Apple IOKit requires sudo:** `powermetrics` on macOS requires elevated
   privileges. A-LEMS run on Stephen's machine must be launched with sudo
   or the IOKit backend falls back to NoneBackend.

5. **ROCm stub:** No AMD GPU hardware in lab. ROCmBackend interface is
   complete but untested. Activate and validate when AMD hardware joins.

---

## Cross-References

- `07-energy-readers-methodology.md` — CPU RAPL measurement, GPU PP1 section
- `measurement-methodology.md` — Overall A-LEMS measurement model
- arXiv:2605.27599 — "The Energy Blind Spot" (LOCO Workshop paper)

---

## ROCm Backend (AMD GPUs)

### Method ID: `rocm_smi_energy_v1`

Reads the AMD cumulative GPU energy counter through rsmi_dev_energy_count_get() and reports the counter delta over the run.

$$E_{gpu} = \Delta \text{ROCm}_{energy}$$

Status: stub. No AMD GPU is in the lab (as of 2026-06); the method is declared so that the reader can be activated when AMD hardware joins. Values from this method are not validated.

---

## GPU Idle Baseline (2 Sigma Method)

### Method ID: `gpu_baseline_2sigma_v1`

GPU idle power is measured at 10 Hz by the GPU collector during the idle period before an experiment, with the same 2 sigma method as the CPU baseline (see Idle Baseline Methodology in measurement-methodology.md). It is stored in idle_baselines.gpu_power_watts, and the GPU baseline energy of a run is

$$E_{gpu,baseline} = P_{gpu,idle} \times t_{run}$$

### Known Limitations

A stored idle value from a different thermal state can exceed a short run's own GPU power and give negative dynamic energy; such values are logged, not clamped silently (B29), and the per domain idle rules of the B33 contract replace this method for new runs once implemented.

## GPU Memory Traffic (pravaha) { #gpu-l2-traffic-pravaha-v1 }

---
**Method ID:** gpu_l2_traffic_pravaha_v1
**Schema version:** namespace energy_validation e004 (energy_validation_gpu_mem_traffic_runs, energy_validation_gpu_mem_traffic_samples)
**Platforms verified:** NVIDIA Grace GB10 (GN100, aarch64)
**Status:** REVIEW
---

### Overview
During each run's energy window the platform records how many bytes the GPU moves, from five GPU L2 cache counters sampled every `ALEMS_PRAVAHA_INTERVAL_MS` (default 10 ms) by the pravaha library in a separate reader process: copy engine bytes, kernel read miss bytes, kernel write bytes, all read miss bytes and all write bytes.
On GB10, all reads plus all writes estimates the payload crossing NVLink-C2C between CPU memory and the GPU.
Traffic readers are a generic reader family (`alems.readers.traffic`); pravaha is its first plugin, and a machine without a traffic plugin stores a run record with status `unavailable` and its reason.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|---|---|---|---|---|---|
| NVIDIA Grace GB10 | aarch64 | CUPTI PM sampling via pravaha | GPU memory traffic | 0.9 | PENDING |
| Other GPUs | any | none yet | none | none | PLANNED |

### Schema
`energy_validation_gpu_mem_traffic_runs`: one row per run and reader; status (measured, unavailable, failed), reason, library version, driver, CUDA, interval, device, sample count, idle baseline and reader quality as JSON.
`energy_validation_gpu_mem_traffic_samples`: one row per sample; t_start_ns, t_end_ns, interval_ns, the five byte columns, phase, measurement scope (`device_wide`), quality flag.
Raw bytes are stored; background subtraction happens in analysis. Missing values are NULL, never 0. Totals include their source columns: never add the all_* columns to copy_* or kernel_*.

### Method Provenance
MEASURED, layer silicon, confidence 0.9: counts come from the GPU's own counters, validated on GN100 and DGX Spark (see the CAL letter); the remaining uncertainty is device wide scope (other processes on the GPU are counted) and idle background, which analysis removes with the stored baseline. Reaching 1.0 would need per process counters, which the hardware does not provide.

### Query Reference
**Bytes moved per run.** NVIDIA Grace GB10.
```sql
SELECT run_id, SUM(copy_bytes) AS copy_b, SUM(all_read_miss_bytes) AS read_b,
       SUM(all_write_bytes) AS write_b,
       SUM(all_read_miss_bytes) + SUM(all_write_bytes) AS c2c_estimate_b
FROM energy_validation_gpu_mem_traffic_samples
GROUP BY run_id ORDER BY run_id DESC LIMIT 20;
```
**Runs without traffic data and why.**
```sql
SELECT run_id, reader, status, reason FROM energy_validation_gpu_mem_traffic_runs
WHERE status <> 'measured' ORDER BY run_id DESC LIMIT 20;
```

### Verification
1. `pravaha status` reports ready.
2. Run one short experiment; the runs table shows status `measured` and a sample count near window length divided by the interval.
3. A known copy during a run gives copy_bytes within the pravaha documented spread.

### Known Limitations
- **Device wide**: all processes on the GPU are counted. Workaround: dedicated machine (declared per experiment).
- **Not a link meter**: the C2C value is an estimate from L2 traffic, not a link counter.
- **Idle background**: present in every sample. Workaround: subtract the stored baseline in analysis.
- **One reader per GPU**: a second reader is refused; the run records status `failed` with the reason.

## CPU to GPU Link Traffic (PCIe counters) { #link-traffic-pcie-nvml-v1 }

---
**Method ID:** link_traffic_pcie_nvml_v1
**Schema version:** namespace energy_validation e008 (energy_validation_link_traffic_runs, energy_validation_link_traffic_samples)
**Platforms verified:** none yet (x86_64 with an NVIDIA PCIe GPU PENDING)
**Status:** REVIEW
---

### Overview
During each run's energy window the platform records the bytes sent and received over the link between the CPU and the GPU, every `ALEMS_LINK_TRAFFIC_INTERVAL_MS` (default 100 ms).
The reader (`cpu_gpu_link`, plugin alems-plugin-memlink) chooses its source from what NVML reports for the GPU: cumulative PCIe byte counters when the driver has them (this method), else the PCIe throughput rate (the next method).
On a GPU whose link to the CPU is NVLink-C2C (for example NVIDIA Grace GB10), NVML exposes no byte counter for the link; the run record then says `unavailable` and points to the inferred C2C payload in the GPU memory traffic table (pravaha: all read miss bytes plus all write bytes).
On a machine without an NVIDIA GPU or NVML (for example Apple silicon, one shared memory), the record says `unavailable` with the reason `not applicable`.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|---|---|---|---|---|---|
| x86_64 with NVIDIA PCIe GPU | x86_64 | NVML PCIe byte counters | CPU to GPU link traffic | 0.95 | PENDING |
| NVIDIA Grace GB10 | aarch64 | none (C2C, no byte counter) | none | none | NOT_SUPPORTED |
| Apple silicon | arm64 | none (no link) | none | none | NOT_SUPPORTED |

### Schema
`energy_validation_link_traffic_runs`: one row per run and reader; method_id, fidelity, status (measured, unavailable, failed), reason, source (`nvml:pcie` or `nvml:c2c`), interval, sample count, configuration and quality as JSON.
`energy_validation_link_traffic_samples`: one row per interval; link (`pcie`), t_start_ns, t_end_ns, interval_ns, tx_bytes (GPU to host, as NVML defines transmit), rx_bytes (host to GPU), quality flag (VALID, MISSING).
Missing values are NULL, never 0.

### Method Provenance
MEASURED, layer silicon, confidence 0.95: the bytes come from the GPU's own PCIe counters, differenced per interval. The remaining uncertainty is whether protocol overhead is included, which depends on the driver. Reaching 1.0 would need the driver to document what the counters include.

### Query Reference
**Link bytes per run.**
```sql
SELECT run_id, link, SUM(tx_bytes) AS gpu_to_host_b, SUM(rx_bytes) AS host_to_gpu_b
FROM energy_validation_link_traffic_samples
GROUP BY run_id, link ORDER BY run_id DESC LIMIT 20;
```
**Runs without link data and why (for example C2C or not applicable).**
```sql
SELECT run_id, status, reason, source FROM energy_validation_link_traffic_runs
WHERE status <> 'measured' ORDER BY run_id DESC LIMIT 20;
```

### Verification
1. `nvidia-smi -q -d PCIE` (or NVML) shows the GPU on PCIe.
2. Run one short experiment; the runs table shows status `measured` and samples near window length divided by the interval.
3. A known host to GPU copy raises rx_bytes by about the copied amount.

### Known Limitations
- **C2C links**: no byte counter exists; the record is `unavailable`. Workaround: the inferred C2C payload from GPU memory traffic (pravaha).
- **Older drivers**: without byte counters the rate method below is used. Workaround: none needed; the method_id says which.

## CPU to GPU Link Traffic (PCIe rate) { #link-traffic-pcie-rate-v1 }

---
**Method ID:** link_traffic_pcie_rate_v1
**Schema version:** namespace energy_validation e008 (same tables as the PCIe counter method)
**Platforms verified:** none yet
**Status:** REVIEW
---

### Overview
When the driver has no cumulative PCIe byte counters, the `cpu_gpu_link` reader reads NVML's PCIe throughput (KiB/s over NVML's own short window) and multiplies it by each interval's length.

### Platform Coverage
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|---|---|---|---|---|---|
| x86_64 with NVIDIA PCIe GPU, older driver | x86_64 | NVML PCIe throughput | CPU to GPU link traffic | 0.7 | PLANNED |

### Schema
Same tables as the PCIe counter method; method_id `link_traffic_pcie_rate_v1`, fidelity INFERRED.

### Method Provenance
INFERRED, layer silicon, confidence 0.7: the rate is measured over a window shorter than the interval and assumed constant across it, so short bursts can be missed or overcounted. Reaching 1.0 would need cumulative counters (the method above).

### Query Reference
**Runs whose link bytes are rate based.**
```sql
SELECT run_id, method_id, fidelity FROM energy_validation_link_traffic_runs
WHERE method_id = 'link_traffic_pcie_rate_v1' ORDER BY run_id DESC LIMIT 20;
```

### Verification
1. A steady host to GPU copy of known size gives rx_bytes close to the copied amount when summed over the run.

### Known Limitations
- **Sampling, not counting**: bursts shorter than NVML's window are under or over counted. Workaround: prefer a driver with byte counters.

## Per Kernel L2 Traffic (Nsight Compute pass) {#kernel-traffic-ncu-v1}

**Method** `kernel_traffic_ncu_v1`, provenance MEASURED.

**What it answers.** Which GPU kernels moved the bytes that the live pravaha reader reports as a total for a run.

**How.** The workload runs a second time under Nsight Compute. For every kernel launch two L2 counters are read:

| Stored column | Counter | Meaning |
|---|---|---|
| read_sectors | `lts__d_sectors_fill_sysmem.sum` | sectors filled from memory (L2 misses) |
| write_sectors | `lts__t_sectors_aperture_sysmem_op_write.sum` | sectors written toward memory |
| write_requests | `lts__t_requests_aperture_sysmem_op_write.sum` | diagnostic only; one request can touch several sectors |
| device_fill_sectors | `lts__d_sectors_fill_device.sum` | diagnostic only; 0 expected on GB10 |

$B_{read} = 32\,S_{read}$ and $B_{write} = 32\,S_{write}$. These are per kernel L2 read and write bytes, not the logical copy bytes of the copy benchmark: copy engine transfers never appear here.

**Never timed, never used for energy.** Nsight Compute replays each kernel and, with cache control `all` (default), flushes caches before each replay iteration. Extra misses can raise reads relative to a normal run. The pass is a separate execution outside the measured path.

**Comparison with a matched run.** Pass reads are compared with the run's `kernel_read_miss_bytes`, and pass writes with its `kernel_write_bytes`, separately. A ratio is stored only when both measurements cover the same traffic. Otherwise the reason is stored and the ratio is NULL:

| agreement_status | When |
|---|---|
| no_reference | no matched run, or no traffic record for it |
| insufficient_coverage | the matched record is not measured or has no samples |
| scope_mismatch | a kernel regex or launch limit selects a subset |
| device_mismatch | the pass ran on another device than the matched reader |
| zero_reference | the matched kernel bytes were measured as 0 |
| within / outside | both ratios inside or outside the band `ALEMS_KTRAFFIC_TOL` (default 0.25) |
| not_evaluated | the pass failed |

The band is a diagnostic threshold, not an uncertainty. The pravaha reference is device wide and includes setup and background kernels.

**Failures.** A timeout, a nonzero exit, no kernel data, no permission or a missing counter stores status `failed` with the reason, and NULL byte totals. A failed pass never looks like zero traffic.

**Feasibility.** Each pass first runs a probe (a command launching one GPU kernel, set by `ALEMS_KTRAFFIC_PROBE_CMD`; cudaMemset is not a kernel) under the full metric set, and stores pass, fail or unavailable together with the ncu path and version and the driver profiling flag. On Linux, profiling as a normal user needs `options nvidia NVreg_RestrictProfilingToAdminUsers=0` and a reboot.

**Scope.** Supported: targets launched for profiling (commands, benchmark steps). Not supported in this version: an independently running serving engine, because a busy server's launches cannot yet be attributed to the intended request across workers, warm up and batching.
