"""
Tests for traffic result routing in run persistence (spec 46.14): each reader's
result goes to its table_family's tables; a result without table_family goes to
the GPU memory traffic tables exactly as before.

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0.0
"""
import os
import sqlite3
import types

import core.execution.run_persistence as rp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "migrations", "extensions", "energy_validation")


def _persistence_class():
    """The class that owns _insert_traffic (found, never assumed by name)."""
    return next(c for c in vars(rp).values() if isinstance(c, type) and hasattr(c, "_insert_traffic"))


def _db(*migrations):
    conn = sqlite3.connect(":memory:")
    for m in migrations:
        conn.executescript(open(os.path.join(EXT, m)).read())
    return types.SimpleNamespace(db=types.SimpleNamespace(conn=conn, execute=conn.execute)), conn


def _persist(db, result):
    p = object.__new__(_persistence_class())
    p._insert_traffic(db, 7, result)


GPU = {"reader": "pravaha", "method_id": "gpu_l2_traffic_pravaha_v1", "status": "measured", "reason": None,
       "pravaha_version": "1.1", "sample_count": 1,
       "samples": [{"t_start_ns": 1, "t_end_ns": 2, "interval_ns": 1, "all_read_miss_bytes": 64,
                    "all_write_bytes": 32, "measurement_scope": "device_wide"}]}
CPU = {"table_family": "cpu_mem_traffic", "reader": "cpu_mem", "method_id": "cpu_mem_traffic_pmu_v1",
       "fidelity": "INFERRED", "status": "measured", "reason": None, "source": "armv8_pmuv3_0",
       "interval_ms": 100, "sample_count": 1,
       "samples": [{"t_start_ns": 1, "t_end_ns": 2, "interval_ns": 1, "read_bytes": 640, "write_bytes": None,
                    "counts_json": "{}", "measurement_scope": "machine_wide", "quality_flag": "PARTIAL"}]}
LINK = {"table_family": "link_traffic", "reader": "cpu_gpu_link", "method_id": None, "fidelity": None,
        "status": "unavailable", "reason": "C2C link has no byte counter", "source": "nvml:c2c",
        "interval_ms": 100, "sample_count": 0, "samples": []}


def test_each_family_lands_in_its_own_tables():
    db, conn = _db("e004_create_gpu_mem_traffic.sql", "e008_create_cpu_mem_and_link_traffic.sql")
    _persist(db, {"traffic": [GPU, CPU, LINK]})
    assert conn.execute("SELECT reader, pravaha_version FROM energy_validation_gpu_mem_traffic_samples").fetchall() == [("pravaha", "1.1")]
    assert conn.execute("SELECT read_bytes, write_bytes, quality_flag FROM energy_validation_cpu_mem_traffic_samples").fetchall() == [(640, None, "PARTIAL")]
    assert conn.execute("SELECT status, source FROM energy_validation_link_traffic_runs").fetchall() == [("unavailable", "nvml:c2c")]
    assert conn.execute("SELECT COUNT(*) FROM energy_validation_link_traffic_samples").fetchone() == (0,)
    assert conn.execute("SELECT COUNT(*) FROM energy_validation_gpu_mem_traffic_runs").fetchone() == (1,)


def test_missing_family_tables_are_skipped_not_fatal():
    db, conn = _db("e004_create_gpu_mem_traffic.sql")   # e008 not applied
    _persist(db, {"traffic": [GPU, CPU]})
    assert conn.execute("SELECT COUNT(*) FROM energy_validation_gpu_mem_traffic_runs").fetchone() == (1,)


def test_unknown_family_is_not_stored():
    db, conn = _db("e004_create_gpu_mem_traffic.sql", "e008_create_cpu_mem_and_link_traffic.sql")
    _persist(db, {"traffic": [dict(CPU, table_family="nope")]})
    assert conn.execute("SELECT COUNT(*) FROM energy_validation_cpu_mem_traffic_runs").fetchone() == (0,)
