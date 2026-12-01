"""Known answer tests of the energy law evaluator: a law holds on a consistent store and fails on a broken row."""
import sqlite3

from core.validation import energy_laws as el


def _store(tmp_path, dynamic):
    path = tmp_path / "s.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE runs (run_id INTEGER PRIMARY KEY, start_time_ns, pkg_energy_uj, baseline_energy_uj, dynamic_energy_uj)")
    c.execute("INSERT INTO runs VALUES (1, 0, 100, 40, ?)", (dynamic,))
    c.execute("INSERT INTO runs VALUES (2, 0, 100, NULL, 60)")
    c.commit()
    c.close()
    return str(path)


LAW = {"id": "L03", "scope": "run", "op": "=", "tolerance": 1, "unit": "uJ",
       "sql": "SELECT r.run_id, r.pkg_energy_uj, r.baseline_energy_uj + r.dynamic_energy_uj FROM runs r JOIN sel USING (run_id)"}


def test_law_holds_and_null_is_not_measured(tmp_path):
    conn = el.open_ro(_store(tmp_path, 60))
    rows, err = el.evaluate(conn, LAW, el.select_runs(conn, last=10))
    assert err is None
    assert [r[3] for r in rows] == [el.OK, el.UNMEASURED]


def test_law_fails_on_broken_row(tmp_path):
    conn = el.open_ro(_store(tmp_path, 62))
    rows, _ = el.evaluate(conn, LAW, [1])
    assert rows[0][3] == el.FAIL and rows[0][4] == -2
    assert el.summary(LAW, rows)[2] == 1


def test_catalog_loads_and_every_law_is_complete():
    cat = el.load_catalog()
    for law in cat["laws"]:
        assert {"id", "group", "rule", "name", "scope", "op", "tolerance", "unit", "sql"} <= set(law)
        assert law["op"] in ("=", "<=")
