"""Below the coverage floor: single readings shown, exposure and cycling muted; session lookup without v_goal_attempt."""
import sqlite3
from types import SimpleNamespace

from core.validation import thermal_account as ta
from core.validation import thermal_show_html as page


def _w(cov):
    return SimpleNamespace(coverage=cov, start_c=50.0, peak_c=91.5, rise_c=41.5, exposure=12.25, cycling_isolated=1.5,
                           cycling_allocated=2.0, above_s={"85": 7.0, "92": 0.0}, kind="goal")


def test_kept_keys():
    assert {"start_c", "peak_c", "above_85_s", "above_92_s", "teg", "tcg_isolated"} <= set(ta.KEPT_BELOW_FLOOR)
    assert not {"rise_c", "heat_rate_c_s", "time_to_peak_s", "recovery_fall_c", "z", "v_s"} & set(ta.KEPT_BELOW_FLOOR)


def test_session_row_below_floor_shows_readings_and_mutes_totals():
    cells = page._cells(_w(0.81))
    assert "50" in cells[0] and "91" in cells[1]           # start and peak as numbers
    assert "unreliable" in cells[2]                         # rise withheld
    assert "opacity" in cells[3] and "12.25" in cells[3]    # exposure muted
    assert cells[6].startswith("7.0")                       # time above 85 C


def test_session_row_reliable_unchanged():
    cells = page._cells(_w(0.99))
    assert "opacity" not in "".join(cells) and "41" in cells[2]


def test_session_of_goal_without_view():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE goal_attempt (goal_id, run_id, attempt_number)")
    c.execute("INSERT INTO goal_attempt VALUES (5, 9, 1)")
    c.execute("CREATE TABLE run_boundary_reads (run_id, mark, mark_wall_ns)")
    c.execute("INSERT INTO run_boundary_reads VALUES (9, 't0', 150)")
    c.execute("CREATE TABLE te_session (session_id, workload_start_ns, workload_end_ns)")
    c.execute("INSERT INTO te_session VALUES (3, 100, 200)")
    assert ta.session_of_goal(c, 5) == 3
