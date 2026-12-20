"""
core/llm/engine_timing.py: engine phase timing per request (queue, prefill, decode).

SPEC 46.17. Two stages:

1. Insert time (client): every LLM call carries an A-LEMS request id (X-Request-Id).
   insert_fields() decides the timing source for the engine and fills what the
   response itself carries (llama.cpp timings, Ollama durations, cached tokens).
   Engines whose timing arrives later (vLLM OpenTelemetry spans) are marked 'pending'.
2. After the run (ETL, SC-4): fill_run() reads the OTLP spool written by
   scripts/serving/otlp_receiver.py, joins spans to calls by request id, converts the
   engine durations to recorder clock boundaries and writes engine_phase_spans.

Nothing here raises to the caller; every failure becomes NULL plus a null reason
(MIC-1, PAC-1 to 4). Historical runs are never reconstructed.

Python 3.9 compatible (PVC-1 to 4).
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

# Semantics id. Bump when the meaning of any stored field changes (MPC-5 spirit).
TIMING_VERSION = "engine_phase_timing_v1"

_NS_PER_MS = 1_000_000
_NS_PER_S = 1_000_000_000

# vLLM 0.23 span attribute names (vllm/tracing/utils.py). Kept in code, not config,
# because a rename changes semantics and must bump TIMING_VERSION.
_VLLM_ATTR = {
    "request_id": "gen_ai.request.id",
    "queue_s": "gen_ai.latency.time_in_queue",
    "ttft_s": "gen_ai.latency.time_to_first_token",
    "prefill_s": "gen_ai.latency.time_in_model_prefill",
    "decode_s": "gen_ai.latency.time_in_model_decode",
}

# A-LEMS request ids are uuid4 hex; engines may wrap them (vLLM: "chatcmpl-<id>").
_RID_RE = re.compile(r"[0-9a-f]{32}")

_DEFAULT_CONFIG = os.path.join("config", "engine_timing_sources.yaml")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_config(path: Optional[str] = None) -> Dict[str, Any]:
    """
    Load the engine to source map (CQC-6: no hardcoded engine branches).

    Args:
        path: YAML path; defaults to config/engine_timing_sources.yaml.

    Returns:
        Parsed dict, or a minimal default when the file is missing or invalid.
    """
    p = path or _DEFAULT_CONFIG
    try:
        with open(p, "r") as fh:
            cfg = yaml.safe_load(fh) or {}
    except Exception as exc:
        # Missing config must not stop a run; every engine then reports unavailable.
        logger.warning("engine_timing: config %s not loaded: %s", p, exc)
        cfg = {}
    cfg.setdefault("engines", {})
    cfg.setdefault("default", {"source": "unavailable", "reason": "engine_not_configured"})
    return cfg


def engine_entry(cfg: Dict[str, Any], adapter_name: Optional[str]) -> Tuple[str, Dict[str, Any]]:
    """
    Pick the config entry whose match substring occurs in the adapter name.

    Args:
        cfg: output of load_config().
        adapter_name: client adapter name, e.g. 'vllm', 'llama_cpp', 'groq'.

    Returns:
        (engine key, entry dict); ('default', default entry) when nothing matches.
    """
    name = (adapter_name or "").lower()
    for key, entry in cfg["engines"].items():
        for token in entry.get("match", [key]):
            if token.lower() in name:
                return key, entry
    return "default", cfg["default"]


# ---------------------------------------------------------------------------
# Insert time helpers (called by the client before insert_llm_interaction)
# ---------------------------------------------------------------------------

def new_request_id() -> str:
    """Return a fresh A-LEMS request id (uuid4 hex, 32 chars) for X-Request-Id."""
    return uuid.uuid4().hex


def cached_tokens_from_usage(usage: Optional[Dict[str, Any]]) -> Optional[int]:
    """
    Read prompt tokens served from the prefix cache out of an OpenAI style usage block.

    vLLM fills usage.prompt_tokens_details.cached_tokens when started with
    --enable-prompt-tokens-details; SGLang fills the same field. A missing field is
    None (unknown), never 0 (MIC-1).
    """
    if not usage:
        return None
    details = usage.get("prompt_tokens_details") or {}
    val = details.get("cached_tokens")
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def ollama_fields(data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Map Ollama /api/chat duration fields (nanoseconds) to engine neutral columns.

    Ollama gives prefill (prompt_eval_duration) and decode (eval_duration) durations
    but no absolute times and no queue, so boundaries stay NULL with a reason.
    """
    if not data:
        return {}
    out = {}  # type: Dict[str, Any]
    pe, ev = data.get("prompt_eval_duration"), data.get("eval_duration")
    if pe is not None:
        out["prompt_eval_ms"] = pe / _NS_PER_MS
    if ev is not None:
        out["decode_ms"] = ev / _NS_PER_MS
        n = data.get("eval_count")
        # tokens per second only when both count and a positive duration exist
        out["decode_tok_s"] = (n / (ev / _NS_PER_S)) if n and ev > 0 else None
    if data.get("prompt_eval_count") is not None:
        out["prompt_eval_tokens"] = data.get("prompt_eval_count")
    keep = ("prompt_eval_duration", "eval_duration", "load_duration",
            "total_duration", "prompt_eval_count", "eval_count")
    raw = {k: data.get(k) for k in keep if data.get(k) is not None}
    out["engine_timings_json"] = json.dumps(raw) if raw else None
    return out


_RECEIVER_STATE = {}  # type: Dict[str, bool]


def receiver_up(cfg: Dict[str, Any]) -> bool:
    """
    True when the OTLP receiver accepts connections (checked once per process).

    A missing receiver means vLLM spans are dropped; the first failed check logs one
    error naming the fix (start engines with serve_llm.sh), later calls reuse the result.
    """
    ep = cfg.get("otel", {}).get("endpoint", "http://127.0.0.1:4318/v1/traces")
    if ep in _RECEIVER_STATE:
        return _RECEIVER_STATE[ep]
    import socket
    from urllib.parse import urlparse
    u = urlparse(ep)
    try:
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or 4318), timeout=0.5):
            ok = True
    except OSError:
        ok = False
        logger.error("engine_timing: OTLP receiver not listening at %s; vLLM phase timing will be NULL "
                     "(reason receiver_not_running). Start vLLM with /opt/ai-stack/scripts/serve_llm.sh.", ep)
    _RECEIVER_STATE[ep] = ok
    return ok


def insert_fields(adapter_name: Optional[str], request_id: Optional[str],
                  engine_version: Optional[str] = None,
                  have_response_timings: bool = False,
                  cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Engine timing columns known at insert time.

    Args:
        adapter_name: client adapter name (selects the config entry).
        request_id: the X-Request-Id sent with the call, or None.
        engine_version: engine version string when the adapter knows it.
        have_response_timings: True when the response carried timings (llama.cpp, Ollama).
        cfg: preloaded config; loaded when None.

    Returns:
        dict of engine_* columns to merge into phase_metrics. Never raises.
    """
    try:
        cfg = cfg or load_config()
        key, entry = engine_entry(cfg, adapter_name)
        source = entry.get("source", "unavailable")
        out = {
            "engine_request_id": request_id,
            "engine_timing_version": "%s|%s|%s" % (TIMING_VERSION, key, engine_version or "unknown"),
            "engine_timing_source": source,
            "engine_timing_null_reason": None,
        }
        if source == "response" and not have_response_timings:
            # configured for response timings but the engine did not send them
            out["engine_timing_source"] = "unavailable"
            out["engine_timing_null_reason"] = "response_without_timings"
        elif source == "response":
            # durations only: absolute boundaries and queue are not exposed
            out["engine_timing_null_reason"] = entry.get("partial_reason", "durations_only_no_boundaries")
        elif source == "otel" and not request_id:
            out["engine_timing_source"] = "unavailable"
            out["engine_timing_null_reason"] = "no_request_id"
        elif source == "otel" and not receiver_up(cfg):
            # spans would be lost: say so now instead of a silent NULL after the run
            out["engine_timing_source"] = "unavailable"
            out["engine_timing_null_reason"] = "receiver_not_running"
        elif source == "otel":
            out["engine_timing_source"] = "pending"  # filled by fill_run after the run
        else:
            out["engine_timing_null_reason"] = entry.get("reason", "engine_exposes_no_request_timing")
        return out
    except Exception as exc:
        logger.warning("engine_timing.insert_fields failed: %s", exc)
        return {"engine_request_id": request_id, "engine_timing_source": "unavailable",
                "engine_timing_null_reason": "collector_error", "engine_timing_version": TIMING_VERSION}


# Keys the client puts in phase_metrics that the stored interaction row must carry.
INTERACTION_KEYS = ("prompt_cached_tokens", "prompt_eval_tokens", "prompt_eval_ms", "decode_ms",
                    "decode_tok_s", "engine_timings_json", "engine_request_id", "engine_timing_source",
                    "engine_timing_null_reason", "engine_timing_version", "finish_reason")   # finish_reason: 46.18c3c


def interaction_keys(phase_metrics: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Engine timing and cache keys copied from phase_metrics into the interaction row.

    linear.py and agentic.py build the row from an explicit key list; this keeps that
    list in one place. Missing keys map to None (NULL), never 0 (MIC-1).
    """
    pm = phase_metrics or {}
    return {k: pm.get(k) for k in INTERACTION_KEYS}


# ---------------------------------------------------------------------------
# OTLP spool reading and span conversion
# ---------------------------------------------------------------------------

def read_spool(spool_dir: str) -> Iterable[Dict[str, Any]]:
    """
    Yield spans from every spans_*.jsonl file in the spool directory.

    Corrupt lines are skipped with a debug log; the receiver appends one span per line.
    """
    for path in sorted(glob.glob(os.path.join(os.path.expanduser(spool_dir), "spans_*.jsonl"))):
        try:
            with open(path, "r") as fh:
                for line in fh:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        logger.debug("engine_timing: bad spool line in %s", path)
        except OSError as exc:
            logger.warning("engine_timing: spool %s unreadable: %s", path, exc)


def index_spans(spans: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Index spans by the A-LEMS request id found inside the engine request id."""
    out = {}  # type: Dict[str, Dict[str, Any]]
    for sp in spans:
        rid = str((sp.get("attrs") or {}).get(_VLLM_ATTR["request_id"]) or "")
        m = _RID_RE.search(rid)
        if m:
            out[m.group(0)] = sp  # last export wins; vLLM exports each request once
    return out


def _sec_to_ns(v: Any) -> Optional[int]:
    """Seconds (float) to integer ns; None stays None (MIC-1)."""
    if v is None:
        return None
    try:
        return int(round(float(v) * _NS_PER_S))
    except (TypeError, ValueError):
        return None


def vllm_span_fields(span: Dict[str, Any], client_start_ns: Optional[int],
                     client_first_token_ns: Optional[int],
                     uncertainty_ns: int, tolerance_ns: int) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    Convert one vLLM request span into llm_interactions fields and phase intervals.

    Boundaries (recorder clock; engine and recorder share the host wall clock, so
    the offset is 0 and the uncertainty is the configured bound):
        arrival         = span start
        first_scheduled = arrival + time_in_queue
        first_token     = arrival + time_to_first_token
        last_token      = span end
    prefill elapsed = first_token minus first_scheduled; decode elapsed = last minus
    first_token. Active compute comes from time_in_model_prefill and _decode
    (needs --collect-detailed-traces model). With chunked prefill these are the
    envelope intervals; vLLM 0.23 does not export preemption, so the count is NULL.

    Returns:
        (fields, phase rows). A failed clock check returns NULL boundaries with a reason.
    """
    a = span.get("attrs") or {}
    arrival, end = span.get("start_ns"), span.get("end_ns")
    q_ns, ttft_ns = _sec_to_ns(a.get(_VLLM_ATTR["queue_s"])), _sec_to_ns(a.get(_VLLM_ATTR["ttft_s"]))
    pf_ns, dc_ns = _sec_to_ns(a.get(_VLLM_ATTR["prefill_s"])), _sec_to_ns(a.get(_VLLM_ATTR["decode_s"]))
    f = {"engine_timing_source": "otel", "engine_preemption_count": None,
         "engine_clock_uncertainty_ns": uncertainty_ns,
         "engine_prefill_active_ms": pf_ns / _NS_PER_MS if pf_ns is not None else None,
         "engine_decode_active_ms": dc_ns / _NS_PER_MS if dc_ns is not None else None,
         "engine_queue_ms": q_ns / _NS_PER_MS if q_ns is not None else None}
    reasons = ["preemption_not_exported"]
    if pf_ns is None or dc_ns is None:
        reasons.append("no_model_time_collect_detailed_traces_off")
    if arrival is None or end is None or ttft_ns is None or q_ns is None:
        f["engine_timing_null_reason"] = ";".join(reasons + ["span_missing_fields"])
        return f, []
    first_sched, first_tok = arrival + q_ns, arrival + ttft_ns
    # Clock check: the engine cannot see the request before the client sent it, nor
    # emit the first token after the client received it (allowing the tolerance).
    bad = (client_start_ns is not None and arrival < client_start_ns - tolerance_ns) or \
          (client_first_token_ns is not None and first_tok > client_first_token_ns + tolerance_ns)
    if bad or first_tok < first_sched or end < first_tok:
        f["engine_timing_null_reason"] = ";".join(reasons + ["clock_check_failed"])
        return f, []
    f.update({"engine_arrival_ns": arrival, "engine_first_scheduled_ns": first_sched,
              "engine_first_token_ns": first_tok, "engine_last_token_ns": end,
              "prompt_eval_ms": (first_tok - first_sched) / _NS_PER_MS,
              "decode_ms": (end - first_tok) / _NS_PER_MS,
              "engine_timings_json": json.dumps(a, default=str),
              "engine_timing_null_reason": ";".join(reasons)})
    phases = [("queue", arrival, first_sched, None), ("prefill", first_sched, first_tok, pf_ns),
              ("decode", first_tok, end, dc_ns)]
    return f, [{"phase": p, "start_ns": s, "end_ns": e, "active_compute_ns": c} for p, s, e, c in phases]


# ---------------------------------------------------------------------------
# ETL: fill pending rows of one run (SC-4 pattern; writes through the writer)
# ---------------------------------------------------------------------------

_PENDING_SQL = ("SELECT interaction_id, engine_request_id, request_start_ns, first_token_time_ns "
                "FROM llm_interactions WHERE run_id = ? AND engine_request_id IS NOT NULL AND "
                "(engine_timing_source = 'pending' OR engine_timing_null_reason LIKE '%no_trace_span%')")

_UPDATE_COLS = ("engine_timing_source", "engine_timing_null_reason", "engine_queue_ms",
                "engine_arrival_ns", "engine_first_scheduled_ns", "engine_first_token_ns",
                "engine_last_token_ns", "engine_prefill_active_ms", "engine_decode_active_ms",
                "engine_preemption_count", "engine_clock_uncertainty_ns",
                "prompt_eval_ms", "decode_ms", "engine_timings_json")


def _write_row(writer, run_id: int, iid: int, rid: str, f: Dict[str, Any],
               phases: List[Dict[str, Any]]) -> None:
    """Update one llm_interactions row and replace its engine_phase_spans rows (SQL in the store module)."""
    from core.database.engine_timing_store import replace_phase_spans, update_interaction
    update_interaction(writer, iid, {c: f.get(c) for c in _UPDATE_COLS})
    replace_phase_spans(writer, iid, run_id, rid, phases, "otel", TIMING_VERSION)


def fill_run(read_conn, writer, run_id: int, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    """
    Fill engine timing for the pending calls of one run from the OTLP spool.

    Args:
        read_conn: connection used for the SELECT only.
        writer: object with execute(sql, params), the sanctioned writer (WCC-2).
        run_id: run to fill.
        cfg: preloaded config; loaded when None.

    Returns:
        counts {'pending': n, 'filled': n, 'missing': n}. Never raises.
    """
    counts = {"pending": 0, "filled": 0, "missing": 0}
    try:
        cfg = cfg or load_config()
        otel = cfg.get("otel", {})
        rows = read_conn.execute(_PENDING_SQL, (run_id,)).fetchall()
        counts["pending"] = len(rows)
        if not rows:
            return counts
        spool = otel.get("spool_dir", "~/.alems/engine_spool")
        spans = index_spans(read_spool(spool))
        wait_s = float(otel.get("export_wait_s", 0))
        if wait_s > 0 and any(r[1] not in spans for r in rows):
            # vLLM exports spans in batches (about 5 s); wait once, then reread the spool
            import time as _time
            _time.sleep(wait_s)
            spans = index_spans(read_spool(spool))
        unc, tol = int(otel.get("same_host_uncertainty_ns", 1_000_000)), int(otel.get("clock_tolerance_ns", 5_000_000))
        for iid, rid, c_start, c_first in rows:
            sp = spans.get(rid)
            if sp is None:
                counts["missing"] += 1
                _write_row(writer, run_id, iid, rid, {"engine_timing_source": "unavailable",
                           "engine_timing_null_reason": _missing_span_reason(read_conn, run_id)}, [])   # 46.18c4
                continue
            f, phases = vllm_span_fields(sp, c_start, c_first, unc, tol)
            _write_row(writer, run_id, iid, rid, f, phases)
            counts["filled"] += 1 if phases else 0
    except Exception as exc:
        logger.warning("engine_timing.fill_run(run_id=%s) failed: %s", run_id, exc)
    return counts


# ---------------------------------------------------------------------------
# Run path hook (called from run_persistence.run_derived on all three paths, EPS-1)
# ---------------------------------------------------------------------------

_DONE = set()  # run ids filled in this process; the hook may be reached twice per run


class _ConnWriter(object):
    """Fallback when the store exposes no writer handle (WCC-4 known exception, logged)."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        return self._conn.execute(sql, params)

    def commit(self):
        self._conn.commit()


def fill_run_with_db(db, run_id: int, lookback_runs: int = 20) -> Dict[str, int]:
    """
    Fill this run and retry earlier runs whose spans arrived late (no_trace_span).

    Args:
        db: store object with .conn and, when available, a writer handle.
        run_id: the run just persisted.
        lookback_runs: how many earlier run ids to retry.

    Returns:
        counts for this run. Never raises.
    """
    if run_id in _DONE:
        return {"pending": 0, "filled": 0, "missing": 0}
    _DONE.add(run_id)
    try:
        # DatabaseManager keeps the adapter in .db; the adapter holds .conn
        layers = [db, getattr(db, "db", None)]
        conn = next((getattr(o, "conn") for o in layers if o is not None and hasattr(o, "conn")), None)
        if conn is None:
            logger.warning("engine_timing: store has no connection; run %s left pending", run_id)
            return {"pending": 0, "filled": 0, "missing": 0}
        writer = next((w for o in layers if o is not None
                       for w in (getattr(o, "_writer", None), getattr(o, "writer", None))
                       if w is not None and hasattr(w, "execute")), None)
        shim = writer is None
        if shim:
            logger.debug("engine_timing: no writer handle on store, using connection (WCC-4 exception)")
            writer = _ConnWriter(conn)
        cfg = load_config()
        counts = fill_run(conn, writer, run_id, cfg)
        late = conn.execute("SELECT DISTINCT run_id FROM llm_interactions WHERE run_id < ? AND run_id >= ? "
                            "AND engine_timing_null_reason LIKE '%no_trace_span%'",
                            (run_id, run_id - lookback_runs)).fetchall()
        cfg_nowait = dict(cfg, otel=dict(cfg.get("otel", {}), export_wait_s=0))
        for (rid,) in late:
            fill_run(conn, writer, rid, cfg_nowait)
        if shim:
            writer.commit()
        return counts
    except Exception as exc:
        logger.warning("engine_timing.fill_run_with_db(run_id=%s) failed: %s", run_id, exc)
        return {"pending": 0, "filled": 0, "missing": 0}

# ---------------------------------------------------------------------------
# 46.18c4: why a call has no trace span. tracing_off when the engine was served without trace export (its
# serve provenance command has no --otlp-traces-endpoint); no_trace_span when tracing was on, or the
# provenance is unknown, and the span is still missing (a real defect). The two never share a reason;
# runs marked tracing_off are not retried.
# ---------------------------------------------------------------------------
_REASON_CACHE = {}


def _missing_span_reason(read_conn, run_id):
    try:   # per store: run ids repeat across stores; the file path names the store (id for in memory ones)
        _path = read_conn.execute("PRAGMA database_list").fetchone()[2] or id(read_conn)
    except Exception:
        _path = id(read_conn)
    key = (_path, run_id)
    if key in _REASON_CACHE:
        return _REASON_CACHE[key]
    reason = "no_trace_span"
    try:
        import json as _j
        from core.attribution.run_context import provenance_for
        r = read_conn.execute(
            "SELECT r.start_time_ns, (SELECT li.model_name FROM llm_interactions li WHERE li.run_id = r.run_id "
            "AND li.model_name IS NOT NULL LIMIT 1) FROM runs r WHERE r.run_id = ?", (run_id,)).fetchone()
        prov = provenance_for(r[1], r[0]) if r else None
        if prov is not None and "--otlp-traces-endpoint" not in _j.dumps(prov.get("command")):
            reason = "tracing_off"
    except Exception:
        pass
    _REASON_CACHE[key] = reason
    return reason
