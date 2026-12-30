"""46.19 B30: limits from power*_cap, ceilings from power*_max, channel readings in their own table."""
import pathlib
import socket
import sqlite3

import pytest
import yaml

from core.database import schema
from core.database.repositories import power_rails as repo

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _db():
    """In memory store with the power limit tables, created from schema.py (the fresh install path)."""
    c = sqlite3.connect(":memory:")
    for ddl in (schema.CREATE_POWER_LIMITS, schema.CREATE_RUN_POWER_CAPS, schema.CREATE_RUN_POWER_CHANNEL_READINGS):
        c.executescript(ddl)
    return c


def _channels(tmp_path, drop_cap_for=None):
    """Fake limit channels: pl1 on power11, pl2 on power12 (input, cap and max in microwatts)."""
    vals = {11: (30769000, 140000000, 250000000), 12: (27659000, 142000000, 250000000)}
    for i, (inp, cap, mx) in vals.items():
        (tmp_path / f"power{i}_input").write_text(str(inp))
        (tmp_path / f"power{i}_max").write_text(str(mx))
        if i != drop_cap_for:
            (tmp_path / f"power{i}_cap").write_text(str(cap))
    return {"pl1": str(tmp_path / "power11_input"), "pl2": str(tmp_path / "power12_input")}


def _sampler(paths, monkeypatch):
    """PowerRailSampler on the given paths, without remapping them to the live device."""
    import core.readers.hwmon_resolver as hr
    monkeypatch.setattr(hr, "remap_paths", lambda p, kind, *a, **k: dict(p))
    from core.readers.power_rail_sampler import PowerRailSampler
    s = PowerRailSampler(paths)
    s._read_limits_once()
    return s


def test_migration_text_equals_schema():
    sql = (ROOT / "migrations/schema/v153_run_power_caps.sql").read_text()
    for ddl in (schema.CREATE_RUN_POWER_CAPS, schema.CREATE_RUN_POWER_CHANNEL_READINGS):
        assert ddl.strip() in sql
    assert "INSERT INTO" not in sql.upper()                  # DDL only (MSC-4)


def test_adapter_creates_both_tables():
    src = (ROOT / "core/database/sqlite_adapter.py").read_text()
    assert "executescript(CREATE_RUN_POWER_CAPS)" in src
    assert "executescript(CREATE_RUN_POWER_CHANNEL_READINGS)" in src


def test_sampler_reads_cap_max_and_reading(tmp_path, monkeypatch):
    s = _sampler(_channels(tmp_path), monkeypatch)
    assert s._caps_snapshot[1][:2] == (140000.0, 250000.0)
    assert s._caps_snapshot[2][:2] == (142000.0, 250000.0)
    assert s._channel_readings[1][0] == 30769.0
    assert s._limits_snapshot == {}                          # run_power_limits is no longer fed


def test_missing_cap_stays_none(tmp_path, monkeypatch):
    s = _sampler(_channels(tmp_path, drop_cap_for=12), monkeypatch)
    assert s._caps_snapshot[2][:2] == (None, 250000.0)
    c = _db()
    repo.insert_run_power_caps(c, 7, s._caps_snapshot)
    assert c.execute("SELECT cap_mw FROM run_power_caps WHERE run_id=7 AND limit_id=2").fetchone()[0] is None


def test_upsert_fills_missing_values_only():
    c = _db()
    c.execute("INSERT INTO run_power_caps (run_id, limit_id, cap_mw, source) VALUES (1, 1, 140000, 'etl')")
    repo.insert_run_power_caps(c, 1, {1: (999.0, 250000.0, "sampler")})
    assert c.execute("SELECT cap_mw, max_mw, source FROM run_power_caps").fetchone() == (140000.0, 250000.0, "etl")


def test_persistence_no_longer_writes_run_power_limits():
    src = (ROOT / "core/execution/run_persistence.py").read_text()
    assert "insert_run_power_limits(" not in src
    assert "insert_run_power_caps(" in src and "insert_run_power_channel_readings(" in src


def test_known_caps_on_this_machine():
    """Known answer: the configured limits of this host, read live through the sampler into run_power_caps."""
    want = (yaml.safe_load((ROOT / "tests/fixtures/machine/power_caps.yaml").read_text()) or {}).get(socket.gethostname())
    if not want:
        pytest.skip("no known caps for this host")
    from core.readers import hwmon_resolver as hr
    d = hr.find_hwmon()
    if not d:
        pytest.skip("no SPBM device on this host")
    from core.readers.power_rail_sampler import LIMIT_IDS, PowerRailSampler
    s = PowerRailSampler(hr.label_paths(d, "power"))
    s._read_limits_once()
    c = _db()
    repo.insert_run_power_caps(c, 1, s._caps_snapshot)
    got = {k: c.execute("SELECT cap_mw FROM run_power_caps WHERE limit_id=?", (v,)).fetchone()[0]
           for k, v in LIMIT_IDS.items()}
    assert got == {k: float(v) for k, v in want.items()}
