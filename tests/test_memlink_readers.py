"""
Tests for alems-plugin-memlink (spec 46.14): source choice from sysfs, event
encoding from format files, NULL never 0, and the not applicable and C2C paths.

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0.0

Runs without counters or a GPU: sysfs is a temporary folder and NVML is a fake module.
"""
import json
import sys
import types

import pytest

from alems_plugin_memlink import cpu_mem, link, perf


def _pmu(root, name, ptype, events, formats, cpus="0-1"):
    """One fake PMU device folder under root."""
    d = root / name
    (d / "events").mkdir(parents=True)
    (d / "format").mkdir()
    (d / "type").write_text(str(ptype))
    (d / "cpus").write_text(cpus)
    for ev, text in events.items():
        (d / "events" / ev).write_text(text)
    for field, spec in formats.items():
        (d / "format" / field).write_text(spec)
    return d


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    monkeypatch.setattr(perf, "SYSFS_PMU_ROOT", str(tmp_path))
    return tmp_path


def test_arm_core_pmu_is_chosen_and_inferred(sysfs):
    _pmu(sysfs, "armv8_pmuv3_0", 10, {"ll_cache_miss_rd": "event=0x0037", "l2d_cache_wb": "event=0x0018"},
         {"event": "config:0-15"})
    src = cpu_mem.find_source()
    assert src["method_id"] == "cpu_mem_traffic_pmu_v1" and src["fidelity"] == "INFERRED"
    assert src["pmus"] == ["armv8_pmuv3_0"]


def test_memory_controller_wins_over_core_pmu(sysfs):
    _pmu(sysfs, "armv8_pmuv3_0", 10, {"ll_cache_miss_rd": "event=0x37", "l2d_cache_wb": "event=0x18"},
         {"event": "config:0-15"})
    _pmu(sysfs, "uncore_imc_0", 20, {"cas_count_read": "event=0x04,umask=0x03",
                                     "cas_count_write": "event=0x04,umask=0x0c"},
         {"event": "config:0-7", "umask": "config:8-15"}, cpus="0")
    src = cpu_mem.find_source()
    assert src["method_id"] == "cpu_mem_traffic_imc_v1" and src["fidelity"] == "MEASURED"


def test_event_encoding_comes_from_format_files(sysfs):
    _pmu(sysfs, "uncore_imc_0", 20, {"cas_count_read": "event=0x04,umask=0x03"},
         {"event": "config:0-7", "umask": "config:8-15"})
    assert perf.event_config("uncore_imc_0", "cas_count_read")["config"] == 0x04 | (0x03 << 8)


def test_byte_factor_from_scale_and_unit(sysfs):
    d = _pmu(sysfs, "uncore_imc_0", 20, {"cas_count_read": "event=0x04"}, {"event": "config:0-7"})
    (d / "events" / "cas_count_read.scale").write_text("6.103515625e-05")
    (d / "events" / "cas_count_read.unit").write_text("MiB")
    assert perf.event_byte_factor("uncore_imc_0", "cas_count_read") == pytest.approx(64.0)


def test_no_source_is_unavailable_with_reason(sysfs, monkeypatch):
    monkeypatch.setattr(perf, "paranoid_level", lambda: -1)
    r = cpu_mem.CpuMemTrafficReader()
    assert r.is_available() is False
    res = r.unavailable_result()
    assert res["status"] == "unavailable" and "checked" in res["reason"]
    assert res["table_family"] == "cpu_mem_traffic" and res["method_id"] is None


def test_paranoid_above_zero_is_unavailable(sysfs, monkeypatch):
    monkeypatch.setattr(perf, "paranoid_level", lambda: 2)
    r = cpu_mem.CpuMemTrafficReader()
    assert r.is_available() is False and "paranoid=2" in r.unavailable_result()["reason"]


def test_disabled_switch(monkeypatch):
    monkeypatch.setenv("ALEMS_CPU_MEM_ENABLED", "0")
    assert cpu_mem.CpuMemTrafficReader().is_available() is False


def test_sample_bytes_and_null_on_missed_read():
    r = cpu_mem.CpuMemTrafficReader()
    r._fds = [(3, "read", 64), (4, "write", 64)]
    s = r._sample([100, 10], [110, 12], 0, 100)
    assert (s["read_bytes"], s["write_bytes"]) == (640, 128) and s["quality_flag"] == "VALID"
    assert json.loads(s["counts_json"]) == {"read": 10, "write": 2}
    s = r._sample([100, None], [110, 12], 0, 100)
    assert s["read_bytes"] == 640 and s["write_bytes"] is None and s["quality_flag"] == "PARTIAL"


def test_unknown_unit_and_no_line_size_gives_null_not_zero():
    r = cpu_mem.CpuMemTrafficReader()
    r._fds = [(3, "read", None)]
    assert r._sample([1], [5], 0, 1)["read_bytes"] is None


def _fake_nvml(monkeypatch, c2c=False, count=1):
    m = types.ModuleType("pynvml")
    m.nvmlInit = lambda: None
    m.nvmlDeviceGetCount = lambda: count
    m.nvmlDeviceGetHandleByIndex = lambda i: object()
    m.nvmlDeviceGetC2cModeInfoV = lambda h: types.SimpleNamespace(isC2cEnabled=1 if c2c else 0)
    m.NVML_PCIE_UTIL_TX_BYTES, m.NVML_PCIE_UTIL_RX_BYTES = 0, 1
    m.nvmlDeviceGetPcieThroughput = lambda h, k: 1000
    monkeypatch.setitem(sys.modules, "pynvml", m)
    return m


def test_no_nvml_is_not_applicable(monkeypatch):
    monkeypatch.setitem(sys.modules, "pynvml", None)   # import pynvml raises ImportError
    r = link.LinkTrafficReader()
    assert r.is_available() is False and r.unavailable_result()["reason"].startswith("not applicable")


def test_c2c_link_points_to_gpu_traffic_table(monkeypatch):
    _fake_nvml(monkeypatch, c2c=True)
    r = link.LinkTrafficReader()
    assert r.is_available() is False
    res = r.unavailable_result()
    assert "all_read_miss_bytes + all_write_bytes" in res["reason"] and res["source"] == "nvml:c2c"


def test_pcie_rate_is_inferred(monkeypatch):
    _fake_nvml(monkeypatch)
    r = link.LinkTrafficReader()
    assert r.is_available() is True
    res = r._result("measured", None, [])
    assert res["method_id"] == "link_traffic_pcie_rate_v1" and res["fidelity"] == "INFERRED"
    assert r._rate_bytes(0.1) == (int(1000 * 1024 * 0.1), int(1000 * 1024 * 0.1))
