#!/usr/bin/env python3
"""
Local FastAPI stub server for web_search and api_query tools.

Returns deterministic responses keyed by query hash so repeated runs
produce identical data — required for energy measurement reproducibility.
Address from app_settings tools.stub; started on demand by the web_search and api_query
tools (ensure_stub). Replies come from the run's own store, read only.

NOT a real web search. Documented as controlled retrieval endpoint in
methodology doc 24. Real HTTP/TCP — real loopback I/O timing.
"""

import hashlib
import logging
import sqlite3
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

def _connect():
    """The run's own store (store resolver), read only. Raises when it cannot be opened."""
    import os
    path = os.environ.get("ALEMS_STUB_SNAPSHOT")
    if not path:
        from scripts.tools.path_loader import get_alems_db_path
        path = str(get_alems_db_path())
    if not Path(path).exists():
        raise FileNotFoundError("store not found: %s" % path)
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=3.0)

app = FastAPI(title="A-LEMS Tool Stub Server", version="1.0.0")

# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    """Liveness probe — experiment_runner calls this before tool experiments."""
    return {"status": "ok", "fixture_version": __import__("os").environ.get("ALEMS_FIXTURE_VERSION", "live")}


# ---------------------------------------------------------------------------
# /search — controlled information retrieval
# ---------------------------------------------------------------------------

@app.get("/search")
def search(q: str = Query(default="")):
    """
    Deterministic search over experiment data.
    Returns real experiment summary rows matching query keyword.
    Response is keyed by query hash for reproducibility.
    """
    _bench_delay("/search")
    results = _query_experiments(q)
    return JSONResponse(content={
        "query": q,
        "query_hash": hashlib.sha256(q.encode()).hexdigest()[:16],
        "results": results,
        "source": "controlled_retrieval_endpoint",  # explicit paper framing
    })


# ---------------------------------------------------------------------------
# /metrics — current run statistics
# ---------------------------------------------------------------------------

@app.get("/metrics")
def metrics():
    """
    Returns aggregate experiment metrics from live DB.
    Used by tg_sequential_3 and tg_deep_chain_4 tool graphs.
    """
    _bench_delay("/metrics")
    data = _get_metrics()
    return JSONResponse(content=data)


# ---------------------------------------------------------------------------
# /energy_summary — energy attribution summary
# ---------------------------------------------------------------------------

@app.get("/energy_summary")
def energy_summary():
    """
    Returns energy attribution summary for current experiments.
    Used by tg_parallel_2 tool graph — parallel with DB query.
    """
    _bench_delay("/energy_summary")
    data = _get_energy_summary()
    return JSONResponse(content=data)


# ---------------------------------------------------------------------------
# DB helper functions — all read-only, no writes
# ---------------------------------------------------------------------------

def _query_experiments(keyword: str) -> list:
    """
    Read experiment rows where name matches keyword.
    Returns at most 10 rows — sufficient for tool response content.
    """
    try:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT exp_id, name, experiment_type, workflow_type "
            "FROM experiments "
            "WHERE name LIKE ? LIMIT 10",
            (f"%{keyword}%",),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows] or [
            {"title": "No results", "snippet": f"No experiments match: {keyword}"}
        ]
    except Exception as exc:
        logger.warning("stub_server _query_experiments error: %s", exc)
        raise                      # FastAPI answers 500: the tool records a failure


def _get_metrics() -> dict:
    """Returns basic run counts and energy stats from live DB."""
    try:
        conn = _connect()
        row = conn.execute(
            "SELECT COUNT(*) as run_count, "
            "AVG(pkg_energy_uj) as avg_pkg_uj, "
            "MAX(pkg_energy_uj) as max_pkg_uj "
            "FROM runs WHERE pkg_energy_uj > 0"
        ).fetchone()
        conn.close()
        return {
            "run_count": row[0],
            "avg_pkg_energy_uj": round(row[1], 2) if row[1] is not None else None,   # metrics_null_v1: unknown is null
            "max_pkg_energy_uj": round(row[2], 2) if row[2] is not None else None,
            **_source_label("live_experiments_db"),   # 46.18c3d
        }
    except Exception as exc:
        logger.warning("stub_server _get_metrics error: %s", exc)
        raise


def _get_energy_summary() -> dict:
    """Returns energy attribution summary — workflow_type breakdown."""
    try:
        conn = _connect()
        rows = conn.execute(
            "SELECT workflow_type, "
            "COUNT(*) as goals, "
            "AVG(overhead_fraction) as avg_overhead "
            "FROM goal_execution "
            "GROUP BY workflow_type"
        ).fetchall()
        conn.close()
        return {
            "breakdown": [
                {"workflow_type": r[0], "goals": r[1],
                 "avg_overhead_fraction": round(r[2], 4) if r[2] is not None else None}
                for r in rows
            ],
            **_source_label("goal_execution_table"),   # 46.18c3d
        }
    except Exception as exc:
        logger.warning("stub_server _get_energy_summary error: %s", exc)
        raise


# ---------------------------------------------------------------------------
# In-process launch helper — called by experiment_runner
# ---------------------------------------------------------------------------

_server_thread: threading.Thread = None


def start_stub_server(port: int, host: str) -> bool:
    """
    Start stub server in background daemon thread.
    Returns True if started, False if already running or failed.
    Idempotent — safe to call multiple times.
    Called by experiment_runner before any tool-using experiment.
    """
    global _server_thread

    # Check if already running via health endpoint
    try:
        import requests
        resp = requests.get(f"http://{host}:{port}/health", timeout=1.0)
        if resp.status_code == 200:
            logger.info("Stub server already running on port %d", port)
            return True
    except Exception:
        pass  # not running — proceed to start

    def _run():
        config = uvicorn.Config(
            app, host=host, port=port,
            log_level="warning",  # suppress uvicorn request logs in experiment output
        )
        server = uvicorn.Server(config)
        server.run()

    try:
        _server_thread = threading.Thread(target=_run, daemon=True)
        _server_thread.start()
        # Wait briefly for startup — 1s is sufficient for local loopback
        import time
        time.sleep(1.0)
        import requests
        ok = requests.get(f"http://{host}:{port}/health", timeout=1.0).status_code == 200
        logger.info("Stub server on %s:%d %s", host, port, "started" if ok else "did not answer")
        return ok
    except Exception as exc:
        logger.warning("Could not start stub server: %s", exc)
        return False


_STUB_URL = None   # base URL once this process has a running stub


def stub_address():
    """(host, port) of the tool stub from app_settings tools.stub; None when not configured."""
    try:
        from core.config_loader import ConfigLoader
        stub = (ConfigLoader().get_settings().get("tools") or {}).get("stub") or {}
    except Exception as exc:
        logger.warning("tools.stub settings unreadable: %s", exc)
        return None
    if not stub.get("host") or not stub.get("port"):
        return None
    return str(stub["host"]), int(stub["port"])


def ensure_stub():
    """Base URL of a running stub, started once per process if down; None if not configured or not answering."""
    global _STUB_URL
    if _STUB_URL:
        return _STUB_URL
    addr = stub_address()
    if addr is None:
        logger.warning("tool stub not configured: app_settings tools.stub.host and tools.stub.port")
        return None
    host, port = addr
    if start_stub_server(port, host):
        _STUB_URL = "http://%s:%d" % (host, port)
        _check_stub_fixture(_STUB_URL)   # 46.18c2: a stub started elsewhere must serve the same fixtures
    return _STUB_URL

# ---------------------------------------------------------------------------
# 46.18c2 (B16): benchmark mode helpers
# ---------------------------------------------------------------------------
def _bench_delay(endpoint):
    """Fixed service time per endpoint in benchmark mode (config stub_delays_s); none otherwise."""
    from core.execution.tools import fixtures as _fx
    d = _fx.endpoint_delay_s(endpoint)
    if d > 0:
        import time as _t
        _t.sleep(d)


def _check_stub_fixture(base_url):
    """In benchmark mode the running stub must report this process's fixture_version, else refuse."""
    from core.execution.tools import fixtures as _fx
    if not _fx.benchmark_mode():
        return
    import requests
    want = _fx.activate()["fixture_version"]   # 46.18c3s: activate first, so this process reports its version
    got = requests.get(base_url + "/health", timeout=2.0).json().get("fixture_version")
    if got != want:
        global _STUB_URL
        _STUB_URL = None   # 46.18c3s: a refused stub is never reused
        raise _fx.BenchmarkFixtureError("stub at %s serves fixture_version %s, expected %s (stop the other stub)"
                                        % (base_url, got, want))

# ---------------------------------------------------------------------------
# 46.18c3d: a reply served from the snapshot says so, with the snapshot hash
# ---------------------------------------------------------------------------
_SNAP_SHA = {}


def _source_label(live_name):
    """{"source": live_name} on the live store; {"source": "snapshot", "snapshot_sha256": ...} on a snapshot."""
    import os as _os
    path = _os.environ.get("ALEMS_STUB_SNAPSHOT")
    if not path:
        return {"source": live_name}
    if path not in _SNAP_SHA:
        from core.execution.tools.fixtures import sha256_file
        _SNAP_SHA[path] = sha256_file(path)
    return {"source": "snapshot", "snapshot_sha256": _SNAP_SHA[path]}
