"""task_energy_v1: wall energy over the task window, attempts and goals carry task energy."""
import sqlite3

from core.attribution import task_energy as te


def _store():
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE energy_domains (domain_id INT, name TEXT);
    INSERT INTO energy_domains VALUES (1, 'PACKAGE'), (28, 'DC_INPUT');
    CREATE TABLE runs (run_id INT, baseline_id TEXT, pkg_energy_uj INT, dynamic_energy_uj INT,
                       wall_energy_uj INT, wall_idle_uj INT, wall_dynamic_uj INT, wall_method TEXT);
    INSERT INTO runs VALUES (1, 'b', 400000000, 300000000, NULL, NULL, NULL, NULL),
                            (2, 'b', 100000000, 60000000, NULL, NULL, NULL, NULL),
                            (3, 'b', 400000000, 300000000, NULL, NULL, NULL, NULL);
    CREATE TABLE run_boundary_reads (run_id INT, mark TEXT, domain_id INT, value_uj INT, mark_wall_ns INT);
    INSERT INTO run_boundary_reads VALUES (1, 't0', 1, 0, 1000000000), (1, 't1', 1, 0, 3000000000),
                                          (3, 't0', 1, 0, 1000000000), (3, 't1', 1, 0, 3000000000);
    CREATE TABLE energy_samples_v2 (sample_id INT, run_id INT, timestamp_ns INT, interval_ns INT);
    CREATE TABLE energy_sample_domains (sample_id INT, run_id INT, domain_id INT, energy_uj INT);
    INSERT INTO energy_samples_v2 VALUES (1, 1, 1000000000, 1000000000), (2, 1, 2000000000, 1000000000),
                                         (3, 1, 3000000000, 1000000000), (4, 1, 4000000000, 1000000000),
                                         (5, 3, 1500000000, 500000000), (6, 3, 3500000000, 2000000000);
    INSERT INTO energy_sample_domains VALUES (1, 1, 28, 999), (2, 1, 28, 250000000), (3, 1, 28, 250000000), (4, 1, 28, 999),
                                            (5, 3, 28, 50000000), (6, 3, 28, 400000000);
    CREATE TABLE idle_baseline_domains (baseline_id TEXT, domain_id INT, power_watts REAL, std_watts REAL);
    INSERT INTO idle_baseline_domains VALUES ('b', 28, 52.0, 1.0);
    CREATE TABLE goal_attempt (attempt_id INT, goal_id INT, run_id INT, is_winning INT, task_energy_uj INT,
                               task_dynamic_uj INT, wall_energy_uj INT, wall_dynamic_uj INT);
    INSERT INTO goal_attempt VALUES (1, 9, 2, 0, NULL, NULL, NULL, NULL), (2, 9, 1, 1, NULL, NULL, NULL, NULL);
    CREATE TABLE goal_execution (goal_id INT, task_energy_uj INT, task_dynamic_uj INT, task_energy_successful_uj INT,
                                 task_energy_overhead_uj INT, wall_energy_uj INT, wall_dynamic_uj INT);
    INSERT INTO goal_execution VALUES (9, NULL, NULL, NULL, NULL, NULL, NULL);
    """)
    return c


def test_wall_sums_readings_inside_the_task_window_only():
    c = _store()
    assert te.compute_wall(1, c, names=["DC_INPUT"]) == 500000000       # readings ending in (t0, t1]
    g, i, d, m = c.execute("SELECT wall_energy_uj, wall_idle_uj, wall_dynamic_uj, wall_method FROM runs WHERE run_id = 1").fetchone()
    assert i == 100000000 and d == 400000000 and m == "task_energy_v1:DC_INPUT"   # (52 - 2) W x 2 s


def test_reader_stall_is_shared_by_overlap():
    """A reading ending after t1 that covers a 2 s stall: 1.5 s of it lies in the task, so 3/4 of its energy."""
    c = _store()
    # old rule (whole reading to the window of its end stamp) gave 50 J here and booked 400 J to post
    assert te.compute_wall(3, c, names=["DC_INPUT"]) == 350000000


def test_run_without_marks_or_meter_stays_unknown():
    c = _store()
    assert te.compute_wall(2, c, names=["DC_INPUT"]) is None
    assert c.execute("SELECT wall_energy_uj FROM runs WHERE run_id = 2").fetchone()[0] is None


def test_goal_sums_runs_and_splits_successful_and_overhead():
    c = _store()
    te.compute_wall(1, c, names=["DC_INPUT"])
    assert te.refresh_goal(9, c) == 2
    t, d, s, o, w, wd = c.execute("SELECT task_energy_uj, task_dynamic_uj, task_energy_successful_uj, task_energy_overhead_uj, "
                                  "wall_energy_uj, wall_dynamic_uj FROM goal_execution").fetchone()
    assert (t, d, s, o) == (500000000, 360000000, 400000000, 100000000)
    assert w is None and wd is None                                       # run 2 has no wall reading: goal wall unknown


def test_llm_calls_counted_from_interactions():
    """Every recorded call counts (a failed or retried call cost energy); a run without calls gets 0."""
    c = _store()
    c.executescript("ALTER TABLE runs ADD COLUMN llm_calls INT; CREATE TABLE llm_interactions (interaction_id INT, run_id INT);"
                    "INSERT INTO llm_interactions VALUES (1, 1), (2, 1), (3, 1);")
    assert te.count_llm_calls(1, c) == 3 and te.count_llm_calls(2, c) == 0
    assert c.execute("SELECT llm_calls FROM runs ORDER BY run_id").fetchall() == [(3,), (0,), (None,)]
