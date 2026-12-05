"""
Test: GPU process log window hand over, and the ARM cpu row stores NULL, never 0.0, when unread.

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

from core.readers import gpu_collector as gc
from core.execution.arm_cpu_sample_builder import _build_arm_cpu_sample_row


def test_take_process_samples_window():
    gc._PROC_LOG[:] = [{"timestamp_ns": t, "pid": 1} for t in (5, 15, 25)]
    got = gc.take_process_samples(10, 20)
    assert [s["timestamp_ns"] for s in got] == [15]
    assert [s["timestamp_ns"] for s in gc._PROC_LOG] == [25]


def test_arm_row_null_not_zero():
    row = _build_arm_cpu_sample_row(1, {"perf_counters": {"ipc": 0.5}})
    assert row["cpu_avg_mhz"] is None and row["cpu_util_percent"] is None
    row = _build_arm_cpu_sample_row(1, {"perf_counters": {"ipc": 0.5},
                                        "ml_features": {"frequency_mhz": 2000.0, "cpu_active_ratio": 0.25}})
    assert row["cpu_avg_mhz"] == 2000.0 and row["cpu_util_percent"] == 25.0
