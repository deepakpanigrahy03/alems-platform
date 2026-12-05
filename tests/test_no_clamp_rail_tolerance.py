"""
Test: no clamped zero for dynamic energy; P6 and P7 carry the absolute rail tolerance.

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

import inspect
from pathlib import Path

import yaml

from core.analysis import energy_analyzer


def test_no_clamp():
    src = inspect.getsource(energy_analyzer)
    assert "max(0, package_uj - idle_uj)" not in src
    assert "max(0, gpu_total_uj - gpu_baseline_uj)" not in src
    assert "if dynamic_energy_uj is None:" in src


def test_rail_laws_absolute_term():
    p = Path(__file__).resolve().parents[1] / "config" / "energy_laws.yaml"
    laws = {l["id"]: l for l in yaml.safe_load(p.read_text())["laws"]}
    for k in ("P6", "P7"):
        assert "0.0006 * (m.t1 - m.t0)" in laws[k]["sql"]
