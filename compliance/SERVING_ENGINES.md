# Serving engines for A-LEMS measurement runs

Binding for every agent and developer who starts an inference engine for an A-LEMS run.
Introduced with schema version 144 (engine phase timing per request).

## Why this matters
A-LEMS records per call engine timing (queue, prefill, decode) and prefix cache hits only when the engine is started with the flags below.
Runs started otherwise still work, but those fields are NULL with a reason, and the data cannot be recovered later.

## vLLM (0.23, venv /opt/ai-stack/envs/vllm-env)
`serve_llm.sh` adds all required flags by default:
`--enable-prompt-tokens-details` (cached tokens per call), `--enable-request-id-headers`,
`--otlp-traces-endpoint http://127.0.0.1:4318/v1/traces`, `--collect-detailed-traces model`,
and starts the local OTLP receiver (`scripts/serving/otlp_receiver.py`, spool `~/.alems/engine_spool`).

```bash
VLLM_SERVER_DEV_MODE=1 bash /opt/ai-stack/scripts/serve_llm.sh Qwen/Qwen3-4B-Instruct-2507
# check: receiver up and flags present
ss -ltn | grep ':4318 '
bash /opt/ai-stack/scripts/serve_llm.sh print Qwen/Qwen3-4B-Instruct-2507 | grep -o "otlp-traces-endpoint[^ ]*"
```
`ALEMS_TRACE=0` turns tracing off (only for overhead comparison runs; record it in the run notes).

## SGLang (0.5.20, venv /opt/ai-stack/envs/sglang-env)
```bash
bash /opt/ai-stack/scripts/serve_sglang.sh mistralai/Mistral-7B-Instruct-v0.3 30000
```
Cached tokens per call are recorded. Phase timing is NULL with reason `sglang_0.5.20_trace_fields_not_verified` until its trace fields are verified.

## llama.cpp (llama-server)
No extra flags. Its per response `timings` fill prefill and decode durations; queue and absolute boundaries are NULL with reason `durations_only_no_boundaries_no_queue`.

## Ollama
No extra flags. Response durations fill prefill and decode; boundaries NULL as for llama.cpp.

## TensorRT-LLM, Colibri, cloud APIs
No per request engine timing: NULL with a reason.

## After every run
```bash
# vLLM spans are joined automatically at the end of each run (run_derived); late spans are retried on the next run
python scripts/test_exp_integrity.py --latest                    # warns on pending rows and missing cached tokens
```

## Field vocabulary { #field-vocabulary }

Every value a reader can meet in these fields, what it means, and whether it signals a defect.

### finish_reason (llm_interactions, schema v149)
| value | meaning | defect |
|---|---|---|
| stop | the model ended its answer itself (end of text token or stop sequence): a complete answer | no |
| length | the answer was cut at max_tokens: incomplete | no (a budget limit; check max_tokens) |
| tool_calls | the model stopped to call a tool | no |
| NULL | the server sent no finish reason (rows before schema v149 also NULL) | no |

### engine_timing_source (llm_interactions)
| value | meaning |
|---|---|
| otel | queue, prefill and decode from the engine's OpenTelemetry request span (vLLM with tracing on) |
| response | durations from the response itself (llama.cpp timings, Ollama durations); no start times, no queue |
| pending | written before the trace span arrived; replaced after the run |
| unavailable | no engine timing; the null reason says why |

### engine_timing_null_reason (llm_interactions)
| value | meaning | defect |
|---|---|---|
| tracing_off | the engine was served without trace export (ALEMS_TRACE=0); expected | no |
| no_trace_span | tracing was on (or provenance unknown) but no span arrived for this request | yes: investigate the receiver and spool |
| receiver_not_running | the trace receiver was not listening when the call was made | yes for tracing on runs |
| durations_only_no_boundaries_no_queue | response timings carry durations only: no phase start times, no queue time (llama.cpp) | no |
| preemption_not_exported | timing present; the engine does not export preemption counts | no |
| remote_api_no_engine_timing | cloud or remote API: no engine timing exists | no |
| sglang_0.5.20_trace_fields_not_verified, tensorrt_* | engine not verified for timing | no (engine limit) |

### ttft_null_reason (llm_interactions)
| value | meaning | defect |
|---|---|---|
| stream_failed_fallback | streaming failed; the call fell back to a non streamed request | investigate if frequent |
| zero_tokens | the reply carried no tokens | no |
| call_failed | the call failed before a first token | depends on the error |
| tool_call_path_not_streamed | BFCL calls are sent without streaming by design | no |

### verifier_evidence.how and v_tool_failure_cause.cause
See the Verified Outcomes method document (research/verified-outcomes.md).

## Rules
1. Never start vLLM for a measurement run with `ALEMS_TRACE=0` unless the run is an overhead comparison.
2. Never edit the spool files; they are the raw source for the join.
3. Historical runs are never reconstructed from aggregates.
4. Run every GPU load on the GN100 under the thermal supervisor as usual.
