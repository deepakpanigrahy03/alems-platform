"""energy_parts_v1: parts per window add up to the package; unknown stays NULL."""
import sqlite3

from core.attribution.energy_parts import compute_energy_parts


def _store(with_roles=True):
    c = sqlite3.connect(":memory:")
    role = ", split_role TEXT" if with_roles else ""
    c.executescript("""
    CREATE TABLE energy_domains (domain_id INTEGER PRIMARY KEY, name TEXT, parent_domain_id INT%s);
    CREATE TABLE runs (run_id INT, baseline_id TEXT);
    CREATE TABLE idle_baseline_domains (baseline_id TEXT, domain_id INT, power_watts REAL, std_watts REAL);
    CREATE TABLE run_boundary_reads (run_id INT, mark TEXT, source TEXT, native_key TEXT,
                                     domain_id INT, value_uj INT, mark_wall_ns INT);
    CREATE TABLE run_energy_parts (run_id INT, window_name TEXT, part TEXT, gross_uj INT, idle_uj INT,
                                   dynamic_uj INT, window_ns INT, meters TEXT, method_id TEXT);
    INSERT INTO runs VALUES (45, 'b');
    """ % role)
    if with_roles:
        c.executescript("""INSERT INTO energy_domains VALUES (1, 'PACKAGE', NULL, NULL),
            (5, 'CPU_P', 1, 'cpu'), (6, 'CPU_E', 1, 'cpu'), (7, 'GPU', 1, 'gpu'), (24, 'GPU_DCGM', 1, 'view');""")
    else:
        c.executescript("INSERT INTO energy_domains VALUES (1, 'PACKAGE', NULL), (5, 'CPU_P', 1);")
    c.executescript("""INSERT INTO idle_baseline_domains VALUES ('b', 1, 34.0, 1.0), ('b', 5, 3.0, 0.5),
        ('b', 6, 0.4, 0.25), ('b', 7, 16.0, 1.0), ('b', 24, 13.0, 0.5);""")
    # Marks 1 s apart. Task window: package 400 J, CPU_P 50 J, CPU_E 3 J, GPU 250 J, DCGM 200 J.
    marks = (("before", 0), ("t0", 1000000000), ("t1", 2000000000), ("after", 3000000000))
    per_s = {1: 400000000, 5: 50000000, 6: 3000000, 7: 250000000, 24: 200000000}
    for k, (mark, wall) in enumerate(marks):
        for dom, rate in per_s.items():
            c.execute("INSERT INTO run_boundary_reads VALUES (45, ?, 'energy_reader', ?, ?, ?, ?)",
                      (mark, str(dom), dom, 10 ** 12 + k * rate, wall))
    return c


def _parts(c, window):
    return {r[0]: r[1:] for r in c.execute(
        "SELECT part, gross_uj, idle_uj, dynamic_uj, meters FROM run_energy_parts "
        "WHERE run_id = 45 AND window_name = ?", (window,))}


def test_parts_add_up_to_package_and_view_is_not_summed():
    c = _store()
    assert compute_energy_parts(45, c) == 12            # 3 windows x (package, cpu, gpu, soc_rest)
    p = _parts(c, "task")
    assert p["package"] == (400000000, 32000000, 368000000, "PACKAGE")       # idle 34 - 2 x 1 = 32 W
    assert p["cpu"] == (53000000, 2000000, 51000000, "CPU_P+CPU_E")          # idle 2.0 + 0.0 W
    assert p["gpu"] == (250000000, 14000000, 236000000, "GPU")               # GPU_DCGM never summed
    assert p["soc_rest"] == (97000000, 16000000, 81000000, None)
    for col in range(3):
        assert p["package"][col] == p["cpu"][col] + p["gpu"][col] + p["soc_rest"][col]


def test_missing_idle_gives_null_idle_and_dynamic_but_gross_stays():
    c = _store()
    c.execute("DELETE FROM idle_baseline_domains WHERE domain_id = 6")
    compute_energy_parts(45, c)
    p = _parts(c, "task")
    assert p["cpu"][:3] == (53000000, None, None)
    assert p["soc_rest"][:3] == (97000000, None, None)


def test_store_without_roles_has_package_and_soc_rest_only():
    c = _store(with_roles=False)
    compute_energy_parts(45, c)
    p = _parts(c, "task")
    assert set(p) == {"package", "soc_rest"}
    assert p["soc_rest"][:3] == p["package"][:3]


def test_rerun_replaces_rows():
    c = _store()
    compute_energy_parts(45, c)
    compute_energy_parts(45, c)
    assert c.execute("SELECT COUNT(*) FROM run_energy_parts").fetchone()[0] == 12
