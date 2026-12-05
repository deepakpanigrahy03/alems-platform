"""
Test: GPU backends read power and memory (gpu_samples.power_mw and mem_used_mb were never filled).

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

import inspect

from core.readers import gpu_collector as gc


def test_dcgm_watches_power_and_fb_fields():
    assert gc.DCGMBackend.FIELD_POWER == 155 and gc.DCGMBackend.FIELD_FB_USED == 252
    src = inspect.getsource(gc.DCGMBackend.read_signals)
    assert "power_mw" in src and "mem_used_mb" in src


def test_nvml_reads_power():
    assert "nvmlDeviceGetPowerUsage" in inspect.getsource(gc.NVMLBackend.read_signals)


def test_process_mem_never_raises():
    gc._PROC_CACHE["t"] = 0.0
    v = gc._process_mem_mb(0)
    assert v is None or v >= 0
