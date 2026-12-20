"""
================================================================================
OPENAI COMPAT ADAPTER — covers Groq, OpenAI, Ollama Local, Ollama Remote
================================================================================

Purpose:
    One adapter class for all OpenAI-compatible HTTP APIs.
    Provider differences are only base_url + api_key — zero logic branching.

    Providers handled:
      groq          cloud_api    api.groq.com
      openai        cloud_api    api.openai.com
      ollama_local  local_ollama localhost:11434
      ollama_remote local_ollama 129.153.71.47:11434

    Network metrics captured for cloud providers, zeroed for local ollama —
    because local HTTP to 127.0.0.1 / LAN produces meaningless OS counters.

PAC: inherits TextGenABC — factory resolves, never imported directly elsewhere.

Author: A-LEMS Chunk 7
================================================================================
"""

import json as _json  # module level: engine timings are serialised outside the streaming function
import logging
import time
from typing import Any, Dict, Optional, Tuple

import psutil
import requests

from core.execution.adapters.base import BaseAdapterMixin, TextGenABC

logger = logging.getLogger(__name__)

# Providers whose server rejected stream_options (HTTP 400 or 422). Remembered
# per process so the extra request happens once per provider, not per call
# (correction C1, option B).
_STREAM_OPTIONS_REJECTED = set()

# Providers where HTTP goes over real network — capture OS network counters
_CLOUD_TYPES = {"cloud_api"}

# Ollama chat endpoint path — same for local and remote
_OLLAMA_CHAT_PATH = "/api/chat"

# OpenAI-compat chat completions path (groq, openai)
from core.llm import engine_timing as _engine_timing  # SPEC 46.17
_OAI_CHAT_PATH = "/chat/completions"


class OpenAICompatAdapter(BaseAdapterMixin, TextGenABC):
    """
    Single adapter for all OpenAI-compatible endpoints.

    Dispatches to /api/chat (Ollama) or /chat/completions (cloud)
    based on provider type — both return the same shape to callers.
    """
    # SPEC 35B: serves OpenAI, Groq, NIM, vllm_remote, Ollama.
    # All speak the same OpenAI-compatible HTTP format.
    # Endpoint URL and API key come from provider config, not ENGINE_TYPE.
    ENGINE_TYPE: str = "openai_compat"
    METHOD_ID:   str = "openai_compat"   # registry keys on METHOD_ID

    def __init__(self, provider_config: Dict, model_config: Dict):
        """
        Args:
            provider_config: models.json provider block
            model_config:    models.json per-model block
        """
        super().__init__(provider_config, model_config)

        self._type = provider_config.get("type", "")          # local_ollama vs cloud_api
        self._base_url = provider_config.get("base_url", "").rstrip("/")
        self._api_key_env = provider_config.get("api_key_env", "")
        self._is_ollama = provider_config.get("provider_id", "").startswith("ollama")      # controls endpoint + response parsing
        self._provider_id = provider_config.get("provider_id", "")  # SPEC 46.17: selects the engine timing source
        # derive is_cloud from network_type or is_local — works for all providers
        self._is_cloud = (
            self._type in _CLOUD_TYPES or
            model_config.get("network_type") == "internet" or
            model_config.get("is_local") == False
        )

        # Lazy-resolve API key at call time — env may be set after init
        import os
       # use pre-resolved key if executor injected it, else resolve from env
        self._api_key = model_config.get('_resolved_api_key') or \
                        (os.getenv(self._api_key_env) if self._api_key_env else None)

        # Optional generation settings from a calibration profile (session_plan.generation).
        # Absent: payload, time limit and stream metrics stay exactly as before.
        self._generation = dict(model_config.get("generation") or {})
        self._timeout_s = float(self._generation.get("request_timeout_s") or 120)

    # -------------------------------------------------------------------------
    # Public ABC interface
    # -------------------------------------------------------------------------

    def get_name(self) -> str:
        """
        Returns:
            str: human-readable name for logs
        """
        return f"OpenAICompatAdapter({self.model_id} @ {self._base_url})"

    def is_available(self) -> bool:
        """
        Check adapter readiness without raising.

        For cloud: API key env var must be set.
        For ollama: attempt HEAD to /api/tags — timeout 2s.

        Returns:
            bool
        """
        if self._is_cloud:
            # Cloud requires API key in env
            return bool(self._api_key)
        # Local ollama: ping tags endpoint to verify server is running
        try:
            r = requests.get(f"{self._base_url}/api/tags", timeout=2)
            return r.status_code == 200
        except Exception:
            return False

    def call(self, prompt: str, temperature: float) -> Dict[str, Any]:
        """
        Execute one inference call against the OpenAI-compat endpoint.

        Phase timing mirrors old _call_ollama / _call_cloud exactly
        so harness.py sees identical _current_llm_metrics shape.

        Args:
            prompt:      full prompt string
            temperature: sampling temperature

        Returns:
            Standard adapter result dict (see TextGenABC.call docstring)
        """
        # Reset stream metrics — prevents stale bleed between calls (SPEC_04)
        self._stream_fr, self._stream_tool_calls, self._last_finish_reason = None, {}, None   # 46.18c3c
        self._last_stream_metrics = {}
        # ── Phase 1: PRE-PROCESSING — local JSON build ────────────────────────
        t_pre = time.time()
        payload = self._build_payload(prompt, temperature)
        prompt_bytes = len(str(payload).encode("utf-8"))
        preprocess_ms = (time.time() - t_pre) * 1000

        # ── Network snapshot (cloud only) ─────────────────────────────────────
        net_before = self._get_network_counters() if self._is_cloud else None

        # ── Phase 2: WAIT / INFERENCE ─────────────────────────────────────────
        t_call = time.time()
        try:
            raw = self._http_call(payload)
        except Exception as e:
            logger.error("HTTP call failed [%s]: %s", self.get_name(), e)
            return self._error_result(str(e), preprocess_ms)

        call_ms = (time.time() - t_call) * 1000

        # CPU sample during remote wait — meaningful only for cloud
        cpu_wait = psutil.cpu_percent(interval=0.05) if self._is_cloud else 0.0

        # ── Phase 3: POST-PROCESSING — parse response ─────────────────────────
        t_post = time.time()
        content, tokens = self._parse_response(raw, prompt)
        response_bytes = len(content.encode("utf-8"))
        postprocess_ms = (time.time() - t_post) * 1000

        # ── Assign phase times by provider type ───────────────────────────────
        # Ollama runs inference locally — call_ms is compute, non_local=0
        # Cloud waits for remote inference — call_ms is non_local, compute=0
        if self._is_ollama:
            non_local_ms = 0.0
            local_compute_ms = call_ms
            # Throughput over total time for local (no network bottleneck)
            kbps = self._throughput_kbps(prompt_bytes, response_bytes,
                                          preprocess_ms + call_ms + postprocess_ms)
        else:
            non_local_ms = call_ms
            local_compute_ms = 0.0
            # Throughput over network time only for cloud
            kbps = self._throughput_kbps(prompt_bytes, response_bytes, non_local_ms)

        total_ms = preprocess_ms + call_ms + postprocess_ms

        # ── Network delta (cloud only) ────────────────────────────────────────
        net_delta = {"bytes_sent": 0, "bytes_recv": 0, "tcp_retransmits": None}
        if self._is_cloud and net_before:
            net_delta = self._network_delta(net_before, self._get_network_counters())
        stream_metrics = getattr(self, '_last_stream_metrics', {})
        phase_metrics = self._make_phase_metrics(
            total_time_ms=total_ms,
            preprocess_ms=preprocess_ms,
            non_local_ms=non_local_ms,
            local_compute_ms=local_compute_ms,
            postprocess_ms=postprocess_ms,
            app_throughput_kbps=kbps,
            cpu_percent_during_wait=cpu_wait,
            # ttft_ms / tpot_ms populated by Chunk 4 streaming — NULL for now
            ttft_ms=stream_metrics.get("ttft_ms"),
            tpot_ms=stream_metrics.get("tpot_ms"),
            token_throughput=stream_metrics.get("token_throughput"),
            streaming_enabled=stream_metrics.get("streaming_enabled", 0),
            first_token_time_ns=stream_metrics.get("first_token_time_ns"),
            last_token_time_ns=stream_metrics.get("last_token_time_ns"), 
            request_start_ns=stream_metrics.get("request_start_ns"),           
        )
        # Why ttft is NULL, if it is (stream_failed_fallback, zero_tokens)
        phase_metrics["ttft_null_reason"] = stream_metrics.get("ttft_null_reason")
        phase_metrics["finish_reason"] = getattr(self, "_last_finish_reason", None)   # 46.18c3c; NULL when absent
        # engine timings (llama-server) under engine neutral names; NULL for engines without them
        _t = stream_metrics.get("engine_timings") or {}
        # cache_n (llama.cpp) first, else usage cached_tokens (vLLM, SGLang); unknown stays NULL
        phase_metrics["prompt_cached_tokens"] = (_t.get("cache_n") if _t.get("cache_n") is not None
                                                 else stream_metrics.get("usage_cached_tokens"))
        phase_metrics["prompt_eval_tokens"] = _t.get("prompt_n")
        phase_metrics["prompt_eval_ms"] = _t.get("prompt_ms")
        phase_metrics["decode_ms"] = _t.get("predicted_ms")
        phase_metrics["decode_tok_s"] = _t.get("predicted_per_second")
        phase_metrics["engine_timings_json"] = _json.dumps(_t) if _t else None
        # SPEC 46.17: source, request id, version and null reason for engine phase timing
        phase_metrics.update(_engine_timing.insert_fields(
            self._provider_id or self.get_name(), stream_metrics.get("request_id"), have_response_timings=bool(_t)))

        return {
            "content": content,
            "tokens": tokens,
            "total_time_ms": total_ms,
            "phase_metrics": phase_metrics,
            **net_delta,  # bytes_sent, bytes_recv, tcp_retransmits
        }

    # -------------------------------------------------------------------------
    # Internal helpers
    # -------------------------------------------------------------------------

    def _build_payload(self, prompt: str, temperature: float) -> Dict:
        """
        Build request payload for the appropriate endpoint.

        Ollama uses /api/chat with options.num_predict.
        OpenAI-compat uses /chat/completions with max_tokens.

        Args:
            prompt:      user prompt
            temperature: sampling temperature

        Returns:
            dict payload ready for requests.post json=
        """
        messages = [{"role": "user", "content": prompt}]
        if self._is_ollama:
            return {
                "model": self.model_id,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": temperature,
                    "num_predict": self.max_tokens,
                },
            }
        # OpenAI-compat format (groq, openai)
        payload = {
            "model": self.model_id,
            "messages": messages,
            "max_tokens": self.max_tokens,
            "temperature": temperature,
        }
        # vLLM sampling extras, sent only when a calibration profile set them
        for key in ("n", "min_tokens", "ignore_eos"):
            if self._generation.get(key) is not None:
                payload[key] = self._generation[key]
        return payload

    def _build_headers(self) -> Dict:
        """
        Build HTTP headers — Bearer token for cloud, none for ollama.

        Returns:
            dict headers
        """
        headers = {"Content-Type": "application/json"}
        if self._is_cloud and self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _endpoint_url(self) -> str:
        """
        Resolve full endpoint URL based on provider type.

        Returns:
            str URL
        """
        path = _OLLAMA_CHAT_PATH if self._is_ollama else _OAI_CHAT_PATH
        return f"{self._base_url}{path}"

    def _http_call(self, payload: Dict) -> Dict:
        """
        Execute HTTP POST with streaming enabled to capture TTFT and TPOT.
 
        Streams the response and records first-token and last-token timestamps.
        Assembles the full response body so _parse_response() sees identical
        input as before. Stores timing in self._last_stream_metrics for call()
        to pick up — avoids changing the return type of this method.
 
        For providers that do not support SSE streaming (e.g. custom endpoints
        with openai_compat=True but no stream support), falls back to
        non-streaming POST gracefully.
 
        Args:
            payload: dict ready for requests.post json= parameter
 
        Returns:
            dict: parsed JSON response (identical shape to non-streaming)
 
        Raises:
            requests.HTTPError on non-2xx response
        """
        import json as _json
 
        # Inject stream=True into payload — providers ignore unknown fields
        # C1: a streamed response carries usage only when requested
        # (stream_options.include_usage); without it prompt tokens were lost.
        stream_payload = {**payload, "stream": True}
        if self.get_name() not in _STREAM_OPTIONS_REJECTED:
            stream_payload["stream_options"] = {"include_usage": True}
 
        url = self._endpoint_url()
        headers = self._build_headers()
 
        first_token_ns = None
        last_token_ns = None
        chunk_count = 0
        usage_completion_tokens = None
        assembled_content = []
        usage_prompt_tokens = None
        engine_timings = None   # llama-server per response timings (final chunk)
        usage_cached_tokens = None   # prefix cache hit tokens from usage (vLLM, SGLang); unknown stays None
        # SPEC 46.17: A-LEMS request id; vLLM puts it into its request id, so trace spans join on it
        request_id = _engine_timing.new_request_id()
        headers = dict(headers, **{"X-Request-Id": request_id})
 
        request_start_ns = time.time_ns()
 
        try:
            resp = requests.post(
                url,
                json=stream_payload,
                headers=headers,
                timeout=self._timeout_s,
                stream=True,
            )
            # C1 option B: a server that rejects stream_options keeps streaming
            # (TTFT preserved); its prompt tokens stay unknown.
            if resp.status_code in (400, 422) and "stream_options" in stream_payload:
                _STREAM_OPTIONS_REJECTED.add(self.get_name())
                logger.warning(
                    "%s rejected stream_options (HTTP %d); streaming without usage",
                    self.get_name(), resp.status_code,
                )
                stream_payload.pop("stream_options", None)
                resp = requests.post(
                    url,
                    json=stream_payload,
                    headers=headers,
                    timeout=self._timeout_s,
                    stream=True,
                )
            resp.raise_for_status()
 
            for raw_line in resp.iter_lines():
                if not raw_line:
                    continue
                # SSE lines are: b"data: {...}" or b"data: [DONE]"
                line = raw_line.decode("utf-8", errors="replace")
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
 
                try:
                    chunk = _json.loads(data_str)
                except _json.JSONDecodeError:
                    continue
 
                # Capture usage from final chunk if provider sends it
                if chunk.get("usage"):
                    usage_completion_tokens = chunk["usage"].get("completion_tokens")
                    usage_prompt_tokens = chunk["usage"].get("prompt_tokens")
                    usage_cached_tokens = _engine_timing.cached_tokens_from_usage(chunk["usage"])
                if chunk.get("timings"):
                    engine_timings = chunk["timings"]
 
                delta = ""
                generated = False
                choices = chunk.get("choices", [])
                if choices:
                    d = choices[0].get("delta", {}) or {}
                    delta = d.get("content") or ""
                    # 46.18c3c: the real finish reason and the streamed tool calls (assembled per index)
                    self._stream_fr = choices[0].get("finish_reason") or getattr(self, "_stream_fr", None)
                    _tcs = self.__dict__.setdefault("_stream_tool_calls", {})
                    for _tc in d.get("tool_calls") or []:
                        _slot = _tcs.setdefault(_tc.get("index", 0), {"id": None, "type": "function",
                                                                      "function": {"name": "", "arguments": ""}})
                        _slot["id"] = _tc.get("id") or _slot["id"]
                        _fn = _tc.get("function") or {}
                        _slot["function"]["name"] += _fn.get("name") or ""
                        _slot["function"]["arguments"] += _fn.get("arguments") or ""
                    # First generated token of any kind starts ttft: content, a tool
                    # call, or reasoning text (thinking models with a reasoning parser)
                    generated = bool(delta or d.get("tool_calls") or d.get("reasoning_content"))
                if generated and first_token_ns is None:
                    first_token_ns = time.time_ns()
                if generated:
                    last_token_ns = time.time_ns()
 
                if delta:
                    if first_token_ns is None:
                        first_token_ns = time.time_ns()
                    chunk_count += 1
                    assembled_content.append(delta)
                    last_token_ns = time.time_ns()
 
        except Exception as e:
            # Streaming failed — fall back to non-streaming, no TTFT data
            logger.warning(
                "Streaming failed for %s, falling back to non-streaming: %s",
                self.get_name(), e,
            )
            # Capture timing for non-streaming fallback — api_latency_ms
            # must be non-zero for llm_wait_energy_uj to be computed correctly
            _fallback_start_ns = time.time_ns()
            response = requests.post(
                self._endpoint_url(), json=payload, headers=headers, timeout=self._timeout_s
            )
            response.raise_for_status()
            _fallback_end_ns = time.time_ns()
            _fallback_ms = (_fallback_end_ns - _fallback_start_ns) / 1e6
            # Non streamed reply: no first token time exists, so ttft, tpot and
            # throughput are NULL with a reason; api latency still carries _fallback_ms.
            self._last_stream_metrics = {
                "streaming_enabled": 0,
                "ttft_ms": None,
                "tpot_ms": None,
                "token_throughput": None,
                "first_token_time_ns": None,
                "last_token_time_ns": _fallback_end_ns,
                "request_start_ns": request_start_ns,
                "ttft_null_reason": "stream_failed_fallback",
                "request_id": request_id,  # fallback
            }
            logger.debug("fallback round trip %.1f ms (not a ttft)", _fallback_ms)
            return response.json()
 
        # Prefer API token count — providers batch tokens per chunk (Groq)
        # A reported 0 is a value; only a missing count falls back (C1).
        token_count = (
            usage_completion_tokens if usage_completion_tokens is not None else chunk_count
        )
        # C2: a count the provider did not report stays unknown (None, NULL in the store).
        prompt_token_count = usage_prompt_tokens
 
        # Stream end: total time is real even when no token arrived (MIC-1, never 0.0)
        stream_end_ns = last_token_ns or time.time_ns()
        total_ms = (stream_end_ns - request_start_ns) / 1e6
        ttft_ms = tpot_ms = throughput = None
        null_reason = "zero_tokens"
        if first_token_ns is not None:
            # ttft only from a real first token; never derived from total time
            ttft_ms = (first_token_ns - request_start_ns) / 1e6
            decode_ms = total_ms - ttft_ms
            null_reason = None
            if token_count > 1 and int(self._generation.get("n") or 1) <= 1:  # n > 1: NULL, counts mix answers
                tpot_ms = decode_ms / (token_count - 1)
                throughput = token_count / (decode_ms / 1000) if decode_ms > 0 else None
 
        # Store for call() to read — avoids changing return type
        self._last_stream_metrics = {
            "engine_timings": engine_timings,
            "usage_cached_tokens": usage_cached_tokens,
            "request_id": request_id,
            "ttft_ms": ttft_ms,
            "tpot_ms": tpot_ms,
            "token_throughput": throughput,
            "streaming_enabled": 1,
            "first_token_time_ns": first_token_ns,
            "last_token_time_ns": last_token_ns,
            "request_start_ns": request_start_ns,
            "ttft_null_reason": null_reason,
        }
 
        # Reconstruct a minimal OpenAI-compat response dict so _parse_response
        # sees the same shape it always has — no changes needed there
        full_content = "".join(assembled_content)
        return {
            "choices": [
                {"message": dict({"content": full_content},   # 46.18c3c: tool calls kept, real finish reason
                                 **({"tool_calls": [v for _, v in sorted(getattr(self, "_stream_tool_calls", {}).items())]}
                                    if getattr(self, "_stream_tool_calls", None) else {})),
                 "finish_reason": getattr(self, "_stream_fr", None)}
            ],
            "usage": {
                "prompt_tokens": prompt_token_count,
                # chunk_count (timing only) never stands in for a reported count
                "completion_tokens": usage_completion_tokens,
                "total_tokens": (
                    prompt_token_count + usage_completion_tokens
                    if prompt_token_count is not None and usage_completion_tokens is not None
                    else None
                ),
            },
            "_streamed": True,            # internal flag, ignored by _parse_response
        }
 

    def _parse_response(self, data: Dict, prompt: str) -> Tuple[str, Dict]:
        """
        Extract content + token counts from provider response.

        Ollama chat: data['message']['content'], no token counts in body.
        OpenAI-compat: data['choices'][0]['message']['content'] + usage.

        Falls back to word-count tokens if provider omits usage field.

        Args:
            data:   parsed JSON response
            prompt: original prompt (used for word-count fallback)

        Returns:
            Tuple[str, dict]: (content, {prompt, completion, total})
        """
        if self._is_ollama:
            # Ollama returns message.content directly
            content = data.get("message", {}).get("content", "")
            # C2: Ollama /api/chat reports prompt_eval_count and eval_count;
            # absent counts stay unknown (no word count estimate).
            _p = data.get("prompt_eval_count")
            _c = data.get("eval_count")
            tokens = {
                "prompt": _p,
                "completion": _c,
                "total": _p + _c if _p is not None and _c is not None else None,
            }
        else:
            # OpenAI-compat: choices[0].message.content
            if "choices" in data:
                content = data["choices"][0]["message"]["content"]
                self._last_finish_reason = data["choices"][0].get("finish_reason")   # 46.18c3c
                usage = data.get("usage", {})
                # C2: missing usage stays unknown; no word count fallback.
                tokens = {
                    "prompt": usage.get("prompt_tokens"),
                    "completion": usage.get("completion_tokens"),
                    "total": usage.get("total_tokens"),
                }
            else:
                # Unexpected format — log and return raw
                logger.warning("Unexpected response format from %s", self.get_name())
                content = str(data)
                tokens = {}

        return content, tokens

    def _error_result(self, error_msg: str, preprocess_ms: float) -> Dict:
        """
        Build standard error result dict — never raises, always returns.

        Args:
            error_msg:     exception message
            preprocess_ms: time spent before failure

        Returns:
            Standard adapter result dict with empty/zero values
        """
        phase_metrics = self._make_phase_metrics(
            total_time_ms=preprocess_ms,
            preprocess_ms=preprocess_ms,
            non_local_ms=0.0,
            local_compute_ms=0.0,
            postprocess_ms=0.0,
            app_throughput_kbps=0.0,
            cpu_percent_during_wait=0.0,
        )
        return {
            "content": f"Error: {error_msg}",
            "error":   error_msg,             # callers fail the call on this; content alone looked like an answer
            "tokens": {"prompt": None, "completion": None, "total": None},
            "total_time_ms": preprocess_ms,
            "phase_metrics": phase_metrics,
            "bytes_sent": 0,
            "bytes_recv": 0,
            "tcp_retransmits": None,
        }
