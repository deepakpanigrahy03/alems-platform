"""
================================================================================
LLAMA CPP ADAPTER — local GGUF model via llama-cpp-python
================================================================================

Purpose:
    Wraps llama_cpp.Llama for local GGUF file inference.
    Lazy-loads the model on first call — avoids startup cost when not used.
    Previously this logic lived inline in linear.py _call_local() and
    agentic.py _call_llm() provider=='local' branch — now centralised here.

PAC: inherits TextGenABC.
Author: A-LEMS Chunk 7
================================================================================
"""

import logging
import time
from typing import Any, Dict, Optional, Tuple
import os

from core.execution.adapters.base import BaseAdapterMixin, TextGenABC

logger = logging.getLogger(__name__)


class LlamaCppAdapter(BaseAdapterMixin, TextGenABC):
    """
    Adapter for llama-cpp-python GGUF local models.

    No network traffic — all three phases (pre/compute/post) are local CPU.
    non_local_ms is always 0. bytes_sent/recv always 0.
    """
 
    ENGINE_TYPE: str = "llama_cpp"
    METHOD_ID:   str = "llama_cpp"
    
    def __init__(self, provider_config: Dict, model_config: Dict):
        """
        Args:
            provider_config: provider block (type=local_gguf)
            model_config:    model block (model_path, max_tokens, temperature)
        """
        super().__init__(provider_config, model_config)
        from core.storage.resolver import models_dir as get_models_dir
        raw_path = model_config.get("model_path", "")
        # Resolve {models_dir} token — machine-aware path via path_loader
        self._model_path = raw_path.replace("{models_dir}", get_models_dir())
        self._llm = None   # lazy-loaded on first call — avoids cold start on import

    def get_name(self) -> str:
        """Returns: str adapter name"""
        return f"LlamaCppAdapter({self.model_id} @ {self._model_path})"

    def is_available(self) -> bool:
        """
        Check GGUF file exists and llama_cpp importable.

        Returns:
            bool — False if file missing or package not installed
        """
        if not os.path.exists(self._model_path):
            logger.debug("GGUF file not found: %s", self._model_path)
            return False
        try:
            import llama_cpp  # noqa: F401
            return True
        except ImportError:
            logger.debug("llama_cpp not installed")
            return False

    def call(self, prompt: str, temperature: float) -> Dict[str, Any]:
        """
        Run local GGUF inference with phase timing.

        Phase 1: pre-processing (prompt byte count — trivial for local)
        Phase 2: local_compute (llama_cpp inference — the expensive part)
        Phase 3: post-processing (parse response dict)

        Args:
            prompt:      full prompt string
            temperature: sampling temperature

        Returns:
            Standard adapter result dict
        """
        # ── Phase 1: PRE ──────────────────────────────────────────────────────
        t_pre = time.time()
        prompt_bytes = len(prompt.encode("utf-8"))
        preprocess_ms = (time.time() - t_pre) * 1000

        # ── Phase 2: LOCAL COMPUTE ────────────────────────────────────────────
        t_compute = time.time()
        first_token_ns = None
        last_token_ns = None
        chunk_count = 0
        assembled = []
        completion_tokens_from_usage = None
        usage_prompt_tokens = None
        request_start_ns = time.time_ns()
        try:
            self._ensure_loaded()
            stream = self._llm(
                prompt,
                max_tokens=self.max_tokens,
                temperature=temperature,
                echo=False,
                stream=True,
            )
            for chunk in stream:
                text = chunk["choices"][0].get("text", "")
                if chunk.get("usage"):
                    completion_tokens_from_usage = chunk["usage"].get("completion_tokens")
                    usage_prompt_tokens = chunk["usage"].get("prompt_tokens")
                if text:
                    if first_token_ns is None:
                        first_token_ns = time.time_ns()
                    chunk_count += 1
                    assembled.append(text)
                    last_token_ns = time.time_ns()
        except Exception as e:
            logger.error("LlamaCpp inference failed: %s", e)
            return self._error_result(str(e), preprocess_ms)
        local_compute_ms = (time.time() - t_compute) * 1000

        # ── Phase 3: POST ─────────────────────────────────────────────────────
        t_post = time.time()
        content = "".join(assembled).strip()
        response_bytes = len(content.encode("utf-8"))
        token_count = completion_tokens_from_usage if completion_tokens_from_usage else chunk_count
        prompt_token_count = (self._llm.n_tokens - token_count) if self._llm.n_tokens > token_count else 0
        tokens = {
            "prompt": prompt_token_count,
            "completion": token_count,
            "total": token_count + prompt_token_count,
        }
        postprocess_ms = (time.time() - t_post) * 1000

        total_ms = preprocess_ms + local_compute_ms + postprocess_ms

        # Throughput over total time — no network bottleneck for local
        kbps = self._throughput_kbps(prompt_bytes, response_bytes, total_ms)

        phase_metrics = self._make_phase_metrics(
            total_time_ms=total_ms,
            preprocess_ms=preprocess_ms,
            non_local_ms=0.0,         # purely local — no network
            local_compute_ms=local_compute_ms,
            postprocess_ms=postprocess_ms,
            app_throughput_kbps=kbps,
            cpu_percent_during_wait=0.0,  # no wait phase — all active compute
            ttft_ms=(first_token_ns - request_start_ns) / 1e6 if first_token_ns else None,
            tpot_ms=((last_token_ns - first_token_ns) / 1e6) / max(token_count - 1, 1) if first_token_ns and last_token_ns and token_count > 1 else None,
            token_throughput=token_count / (((last_token_ns - first_token_ns) / 1e6) / 1000) if first_token_ns and last_token_ns and token_count > 1 else None,
            streaming_enabled=1,
            first_token_time_ns=first_token_ns,
            last_token_time_ns=last_token_ns,
            request_start_ns=request_start_ns,
        )

        return {
            "content": content,
            "tokens": tokens,
            "total_time_ms": total_ms,
            "phase_metrics": phase_metrics,
            "bytes_sent": 0,      # no network
            "bytes_recv": 0,
            "tcp_retransmits": None,
        }

    # -------------------------------------------------------------------------

    def _ensure_loaded(self):
        """
        Lazy-load the GGUF model on first call.

        Kept separate so call() stays under 50 lines.
        Raises on failure — caller catches and returns error result.
        """
        if self._llm is not None:
            return  # already loaded — early return
        from llama_cpp import Llama
        logger.info("Loading GGUF model: %s", self._model_path)
        
        # CPU thread counts: passed only when the model settings name them, so
        # runs without them keep the library default exactly as before.
        thread_kwargs = {
            key: self.model_config[key]
            for key in ("n_threads", "n_threads_batch")
            if self.model_config.get(key) is not None
        }
        logger.info(
            "llama_cpp threads: n_threads=%s n_threads_batch=%s",
            thread_kwargs.get("n_threads", "library default"),
            thread_kwargs.get("n_threads_batch", "library default"),
        )
        # 45.8 bug 7: reuse the process wide model when load settings match;
        # building a new Llama per run leaked memory until the OS killed us.
        # Thread counts are load settings too, so they are part of the key.
        key = (self._model_path, self.model_config.get("n_ctx", 512),
               self.model_config.get("n_gpu_layers", -1),
               tuple(sorted(thread_kwargs.items())))
        if _LLAMA_CACHE.get("key") == key:
            self._llm = _LLAMA_CACHE["llm"]
            logger.info("Reusing loaded GGUF model: %s (rss_mb=%s)", self._model_path, _rss_mb())
            return
        release_shared_models()  # a changed key frees the old model before loading
        self._llm = Llama(
            model_path=self._model_path,
            n_ctx=self.model_config.get("n_ctx", 512),
            # Library default is 0, CPU-only, even on a CUDA build — confirmed
            # tonight every prior run paid that cost silently. -1 offloads
            # every layer to GPU. Config-driven, same pattern as n_ctx above,
            # so a specific run can still override it if there's ever a real
            # reason to force CPU-only.
            n_gpu_layers=self.model_config.get("n_gpu_layers", -1),
            **thread_kwargs,
        )
        _LLAMA_CACHE["key"] = key
        _LLAMA_CACHE["llm"] = self._llm
        logger.info("Loaded GGUF model once for this process (rss_mb=%s)", _rss_mb())
 

    def _error_result(self, error_msg: str, preprocess_ms: float) -> Dict:
        """
        Standard error result — never raises.

        Args:
            error_msg:     exception string
            preprocess_ms: time before failure

        Returns:
            Standard adapter result dict with zeros
        """
        phase_metrics = self._make_phase_metrics(
            total_time_ms=preprocess_ms, preprocess_ms=preprocess_ms,
            non_local_ms=0.0, local_compute_ms=0.0, postprocess_ms=0.0,
            app_throughput_kbps=0.0, cpu_percent_during_wait=0.0,
        )
        # Classify error_type here so FailureClassifier Layer 2 catches it
        # without relying on string matching in Layer 3 against llama.cpp
        # internal exception messages which vary across versions.
        error_msg_lower = error_msg.lower()
        if "too long" in error_msg_lower or "context" in error_msg_lower or "kv cache" in error_msg_lower:
            _error_type = "context_overflow"
        elif "timeout" in error_msg_lower:
            _error_type = "timeout"
        else:
            _error_type = "crashed"
        return {
            "content": f"Error: {error_msg}",
            "error":   error_msg,             # callers fail the call on this; content alone looked like an answer
            "tokens": {"prompt": 0, "completion": 0, "total": 0},
            "total_time_ms": preprocess_ms,
            "phase_metrics": phase_metrics,
            "bytes_sent": 0, "bytes_recv": 0, "tcp_retransmits": None,
            # error_type enables FailureClassifier Layer 2 — avoids brittle string matching
            "execution": {"status": "failure", "error_type": _error_type, "error_message": error_msg},
        }


# ---------------------------------------------------------------------------
# 45.8 bug 7: process wide model cache.
# One model per process, keyed by (path, n_ctx, n_gpu_layers, threads). Freed when the
# key changes, when a session ends (release_shared_models), and at exit.
# ---------------------------------------------------------------------------
import atexit as _atexit
import gc as _gc

_LLAMA_CACHE = {}  # {"key": tuple, "llm": Llama}


def _rss_mb():
    """Return current resident memory in MB, or None if unreadable.

    Why: bug 7 is verified by flat memory across runs, so log it per run.
    """
    try:
        import psutil
        return round(psutil.Process().memory_info().rss / 1048576.0, 1)
    except Exception as exc:  # psutil missing: say so, never fake a number
        logger.debug("rss unavailable: %s", exc)
        return None


def release_shared_models():
    """Free the process wide llama_cpp model, if any.

    Called on key change, at session end, and at process exit. Safe to call
    twice. Adapters keep a reference only until their next _ensure_loaded.
    """
    llm = _LLAMA_CACHE.pop("llm", None)
    _LLAMA_CACHE.pop("key", None)
    if llm is None:
        return
    close = getattr(llm, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:  # log, do not hide: a failed free can leak
            logger.warning("llama_cpp model close failed: %s", exc)
    del llm
    _gc.collect()
    logger.info("Freed shared GGUF model (rss_mb=%s)", _rss_mb())


_atexit.register(release_shared_models)
