"""Split base = CPU meters; busy ticks include irq and softirq; irq numerator."""
import sqlite3

from core.attribution import attributed_energy as AE


def _store(with_roles=True):
    c = sqlite3.connect(":memory:")
    role = ", split_role TEXT" if with_roles else ""
    c.executescript("""
    CREATE TABLE energy_domains (domain_id INTEGER PRIMARY KEY, name TEXT, is_cumulative INT%s);
    CREATE TABLE energy_samples_v2 (sample_id INTEGER PRIMARY KEY, timestamp_ns INT, interval_ns INT);
    CREATE TABLE energy_sample_domains (sample_id INT, run_id INT, domain_id INT, energy_uj REAL);
    CREATE TABLE runs (run_id INT, baseline_id TEXT);
    CREATE TABLE idle_baseline_domains (baseline_id TEXT, domain_id INT, power_watts REAL, std_watts REAL);
    INSERT INTO runs VALUES (1, 'b');
    INSERT INTO idle_baseline_domains VALUES ('b', 5, 3.0, 0.5), ('b', 6, 0.4, 0.25), ('b', 7, 16.0, 1.0);
    """ % role)
    if with_roles:
        c.executescript("""INSERT INTO energy_domains VALUES (1, 'PACKAGE', 1, NULL), (5, 'CPU_P', 1, 'cpu'),
                           (6, 'CPU_E', 1, 'cpu'), (7, 'GPU', 1, 'gpu');""")
    else:
        c.executescript("INSERT INTO energy_domains VALUES (1, 'PACKAGE', 1), (5, 'CPU_P', 1);")
    for sid, ts in ((1, 200000000), (2, 300000000)):
        c.execute("INSERT INTO energy_samples_v2 VALUES (?, ?, 100000000)", (sid, ts))
        for dom, uj in ((1, 1000000.0), (5, 300000.0), (7, 600000.0)):
            c.execute("INSERT INTO energy_sample_domains VALUES (?, 1, ?, ?)", (sid, dom, uj))
    c.execute("INSERT INTO energy_sample_domains VALUES (1, 1, 6, 20000.0)")   # CPU_E only in reading 1
    return c


def test_cpu_readings_sum_cpu_meters_only():
    readings, idle_w, base = AE.load_cpu_readings(_store(), 1)
    # GPU (600000) is never part of the split; reading 2 lacks CPU_E, so it is left out.
    assert readings == [(100000000, 200000000, 320000.0)]
    # idle = max(0, 3.0 - 2 x 0.5) + max(0, 0.4 - 2 x 0.25) = 2.0 + 0.0
    assert idle_w == 2.0
    assert base == "cpu:CPU_P+CPU_E"


def test_no_roles_means_package_split():
    assert AE.load_cpu_readings(_store(with_roles=False), 1) is None


def test_missing_idle_means_package_split():
    c = _store()
    c.execute("DELETE FROM idle_baseline_domains WHERE domain_id = 6")
    assert AE.load_cpu_readings(c, 1) is None


def _ticks(with_irq):
    c = sqlite3.connect(":memory:")
    irq_cols = (", irq_ticks_start INT, irq_ticks_end INT, softirq_ticks_start INT, softirq_ticks_end INT"
                if with_irq else "")
    c.execute("CREATE TABLE interrupt_samples (run_id INT, sample_start_ns INT, sample_end_ns INT, "
              "proc_ticks_start INT, proc_ticks_end INT, user_ticks_start INT, user_ticks_end INT, "
              "system_ticks_start INT, system_ticks_end INT, nice_ticks_start INT, nice_ticks_end INT%s)"
              % irq_cols)
    row = [1, 0, 100, 0, 5, 0, 10, 0, 5, 0, 0] + ([0, 3, 0, 2] if with_irq else [])
    c.execute("INSERT INTO interrupt_samples VALUES (%s)" % ",".join("?" * len(row)), row)
    return c


def test_busy_includes_irq_and_softirq():
    c = _ticks(with_irq=True)
    assert AE.load_ticks(c, 1) == [(0, 100, 5, 20)]          # busy 10 + 5 + 0 + 3 + 2
    assert AE.load_ticks(c, 1, "irq") == [(0, 100, 5, 20)]   # irq 3 + softirq 2
    assert AE.busy_ticks_label(c, 1) == "user+nice+system+irq+softirq"


def test_rows_without_irq_keep_old_busy_and_unknown_irq():
    c = _ticks(with_irq=False)
    assert AE.load_ticks(c, 1) == [(0, 100, 5, 15)]
    assert AE.load_ticks(c, 1, "irq") == []
    assert AE.busy_ticks_label(c, 1) == "user+nice+system"
