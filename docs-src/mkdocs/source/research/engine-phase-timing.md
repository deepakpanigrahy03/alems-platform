# Engine Phase Timing

---
**Method ID:** engine_phase_timing_v1
**Schema version:** 144 (llm_interactions engine_* columns, engine_phase_spans)
**Platforms verified:** none yet (acceptance pending)
**Status:** DRAFT
**Last updated:** 2026-12-17
---

## Overview { #engine-phase-timing-v1 }
Records, for every LLM call to a local serving engine, how long the request waited in the engine queue, how long prefill took and how long decode took, as intervals on the recorder clock.
Client time to first token mixes queue, transport and harness time, so it cannot stand in for prefill.
Prefill and decode differ in compute and memory pattern, so their boundaries are needed to align power and temperature samples to each inference phase.
Prefix cache hits per call are recorded in `prompt_cached_tokens` for every engine that reports them.

## Platform Coverage { #engine-phase-timing-v1-platform-coverage }
| Platform | Architecture | Source | Canonical Role | Confidence | Status |
|----------|-------------|--------|---------------|------------|--------|
| NVIDIA Grace GB10, vLLM 0.23 | aarch64 | OTLP request span | full phase boundaries | 0.90 | PENDING |
| NVIDIA Grace GB10, llama-server | aarch64 | response timings | durations only | 0.95 | PENDING |
| NVIDIA Grace GB10, SGLang 0.5.20 | aarch64 | none (cached tokens only) | NULL with reason | n/a | PLANNED |
| Any, Ollama | any | response durations | durations only | 0.95 | PENDING |
| Any, TensorRT-LLM | any | none | NULL with reason | n/a | NOT_SUPPORTED |
| Cloud APIs | any | none | NULL with reason | n/a | NOT_SUPPORTED |

## Schema { #engine-phase-timing-v1-schema }
| Column | Type | Meaning |
|---|---|---|
| llm_interactions.engine_request_id | TEXT | A-LEMS request id sent as X-Request-Id; join key |
| llm_interactions.engine_queue_ms | REAL | waiting before first scheduling |
| llm_interactions.prompt_eval_ms | REAL | prefill elapsed (first_token minus first_scheduled) |
| llm_interactions.decode_ms | REAL | decode elapsed (last_token minus first_token) |
| llm_interactions.engine_prefill_active_ms, engine_decode_active_ms | REAL | model compute time inside the phase |
| llm_interactions.engine_arrival_ns, engine_first_scheduled_ns, engine_first_token_ns, engine_last_token_ns | INTEGER | boundaries, recorder clock |
| llm_interactions.engine_preemption_count | INTEGER | NULL: not exported by vLLM 0.23 |
| llm_interactions.engine_clock_uncertainty_ns | INTEGER | bound on the engine to recorder mapping |
| llm_interactions.engine_timing_source | TEXT | otel, response, pending, unavailable |
| llm_interactions.engine_timing_null_reason | TEXT | why fields are NULL (semicolon list) |
| llm_interactions.engine_timing_version | TEXT | method, engine key and engine version |
| engine_phase_spans | table | one row per interval: phase, start_ns, end_ns, active_compute_ns |

## Method Provenance { #engine-phase-timing-v1-provenance }
Provenance MEASURED, layer application, confidence 0.90.
Formula: queue = first_scheduled minus arrival; prefill = first_token minus first_scheduled; decode = last_token minus first_token.
Confidence 0.90: the engine and the recorder read the same host wall clock, so the mapping offset is zero, but span start is taken as engine arrival and the scheduler time is derived from reported durations rather than separate timestamps; the recorded bound is 1 ms.
With chunked prefill, prefill is the envelope from first scheduling to first token, and decode of other requests may interleave; active compute is kept apart from elapsed time.
Reaching 1.0 would need per step scheduler events with absolute timestamps from the engine.

## Query Reference { #engine-phase-timing-v1-queries }
**Phase durations per call in one run**: which calls spent most time queued versus in prefill?
Applies to: vLLM runs.
```sql
SELECT interaction_id, engine_queue_ms, prompt_eval_ms, decode_ms, prompt_cached_tokens
FROM llm_interactions WHERE run_id = <run_id> AND engine_timing_source = 'otel';
```
**Coverage and null reasons**: is phase timing present, and why not where missing?
```sql
SELECT engine_timing_source, engine_timing_null_reason, COUNT(*)
FROM llm_interactions WHERE run_id = <run_id> GROUP BY 1, 2;
```
**Phase intervals for alignment with power and temperature samples**:
```sql
SELECT phase, start_ns, end_ns, (end_ns - start_ns) / 1e6 AS ms, active_compute_ns / 1e6 AS active_ms
FROM engine_phase_spans WHERE run_id = <run_id> ORDER BY start_ns;
```
**Prefix cache hits and misses per call**:
```sql
SELECT interaction_id, prompt_tokens, prompt_cached_tokens, prompt_tokens - prompt_cached_tokens AS missed
FROM llm_interactions WHERE run_id = <run_id> AND prompt_cached_tokens IS NOT NULL;
```

## Verification { #engine-phase-timing-v1-verification }
1. Start vLLM with `serve_llm.sh` (tracing on by default) and check `ss -ltn | grep ':4318 '`.
2. Run 20 requests (short and long prompts); then run the coverage query: at least 95 percent `otel`.
3. Compare five requests against NVTX ranges; boundaries within 50 ms.
4. Repeat with `ALEMS_TRACE=0` and report the latency and throughput difference.

## Known Limitations { #engine-phase-timing-v1-limitations }
- **Preemption**: vLLM 0.23 does not export preemption per request. Workaround: None, accept NULL.
- **Chunked prefill interleaving**: prefill elapsed is an envelope; other requests may run inside it. Workaround: use active compute columns.
- **Short phases**: at 20 Hz a 100 ms phase holds about 2 temperature samples; heating rates are suppressed where samples are too few.
- **SGLang, TensorRT-LLM, cloud APIs**: no per request phase timing. Workaround: None, accept NULL.
- **History**: runs before schema 144 have no engine timing and are never reconstructed.
