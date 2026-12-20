"""46.18: laws G_ABORT1 and G_ABORT2 hold after v151/v152 and catch a violation."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_46_18v151_abort_reason as base  # noqa: E402

sys.path.insert(0, str(base.REPO))
from core.validation import energy_laws as el  # noqa: E402

def _laws(cat):
    """load_catalog may return a list of laws, {"laws": [...]}, or {id: law}."""
    if isinstance(cat, dict):
        if isinstance(cat.get("laws"), list):
            cat = cat["laws"]
        else:
            cat = [dict(v, id=v.get("id", k)) for k, v in cat.items() if isinstance(v, dict)]
    return [l for l in cat if isinstance(l, dict) and "id" in l]


LAWS = {l["id"]: l for l in _laws(el.load_catalog()) if str(l["id"]).startswith("G_ABORT")}


def _status(conn, law):
    rows, err = el.evaluate(conn, law, [1])
    assert err is None, err
    return [r[3] for r in rows]


def test_laws_in_catalog():
    assert set(LAWS) == {"G_ABORT1", "G_ABORT2"}


def test_laws_hold_after_migration(tmp_path):
    c = base._store(tmp_path)
    base._migrate(c, tmp_path)
    for law in LAWS.values():
        assert set(_status(c, law)) == {el.OK}, law["id"]


def test_stale_running_attempt_fails(tmp_path):
    c = base._store(tmp_path)
    base._migrate(c, tmp_path)
    c.execute("PRAGMA foreign_keys = OFF")
    c.execute("INSERT INTO goal_attempt (attempt_id, goal_id, run_id, attempt_number, outcome, status, started_at) "
              "VALUES (77,10,-1,5,'failure','running',datetime('now','-2 days'))")
    c.commit()
    assert el.FAIL in _status(c, LAWS["G_ABORT1"])


def test_view_reading_table_fails(tmp_path):
    c = base._store(tmp_path)
    base._migrate(c, tmp_path)
    c.execute("CREATE VIEW v_bad AS SELECT attempt_id FROM goal_attempt WHERE 1")
    assert el.FAIL in _status(c, LAWS["G_ABORT2"])
