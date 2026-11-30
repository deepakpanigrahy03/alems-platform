"""Batch 1 energy fixes: no invented constants, NULL for unknown, coverage from v4."""
import json
import sqlite3
from pathlib import Path

from core.attribution.attributed_energy import METHOD_ID
from core.attribution.legacy_v1.energy_attribution_etl import (
    _measured_share_coverage_pct, _provider_is_local)

ETL = Path(__file__).resolve().parents[1] / "core/attribution/legacy_v1/energy_attribution_etl.py"


def test_provider_is_local_reads_models_yaml():
    assert _provider_is_local("vllm_local") is True
    assert _provider_is_local("no_such_provider_xyz") is None
    assert _provider_is_local(None) is None


def _store(params):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE measurement_methodology (run_id INT, metric_id TEXT, "
                 "method_id TEXT, parameters_used TEXT)")
    conn.execute("INSERT INTO measurement_methodology VALUES (1, 'attributed_energy_uj', ?, ?)",
                 (METHOD_ID, json.dumps(params)))
    return conn.cursor()


def test_coverage_is_measured_share_of_task():
    cur = _store({"task_ns": 1000, "share_inferred_ns": 100, "unmeasured_ns": 50})
    assert _measured_share_coverage_pct(cur, 1) == 85.0


def test_coverage_null_without_task_length():
    cur = _store({"share_inferred_ns": 0, "unmeasured_ns": 0})
    assert _measured_share_coverage_pct(cur, 1) is None
    assert _measured_share_coverage_pct(cur, 2) is None


def test_no_invented_constants_or_pkg_fallback():
    src = ETL.read_text()
    for bad in ('or pkg)', 'interrupt_rate * 0.5', 'ctx_switches * 1',
                'page_faults * 10', '/ 1024 * 0.1', 'total_attributed'):
        assert bad not in src, bad
