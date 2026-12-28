"""B26: an aborted session is bounded by its recording; its runs and goals are found; closed sessions are unchanged."""
import sqlite3

from core.validation import thermal_account as ta
from core.validation import thermal_laws as tl

S = 10**9


def _store():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE te_session (session_id, start_ns, end_ns, workload_start_ns, workload_end_ns, status)")
    c.execute("INSERT INTO te_session VALUES (1, 0, 100*?, 10*?, 90*?, 'closed')", (S, S, S))
    c.execute("INSERT INTO te_session VALUES (2, 200*?, NULL, NULL, NULL, 'aborted')", (S,))
    c.execute("INSERT INTO te_session VALUES (3, 500*?, 600*?, 510*?, 590*?, 'closed')", (S, S, S, S))
    c.execute("CREATE TABLE te_thermal_samples (session_id, zone_id, timestamp_ns, temp_celsius, quality_flag)")
    c.executemany("INSERT INTO te_thermal_samples VALUES (2, 1, ?, 50.0, 'VALID')", [(t * S,) for t in range(200, 451)])
    c.execute("CREATE TABLE run_boundary_reads (run_id, mark, mark_wall_ns)")
    c.executemany("INSERT INTO run_boundary_reads VALUES (?, 't0', ?)", [(7, 20 * S), (8, 220 * S), (9, 300 * S), (10, 520 * S)])
    return c


def test_closed_session_unchanged():
    assert ta.session_bounds(_store(), 1) == (0, 100 * S, 10 * S, 90 * S, False)


def test_aborted_session_bounded_by_its_last_sample():
    s0, s1, w0, w1, bounded = ta.session_bounds(_store(), 2)
    assert bounded and s0 == 200 * S and s1 == 450 * S       # last sample before the next session start
    assert w0 == 220 * S and w1 == 450 * S                    # first run to the end


def test_runs_and_session_of_run_for_aborted():
    c = _store()
    assert tl.runs_of_session(c, 2) == [8, 9]
    assert ta.session_of_run(c, 8) == 2 and ta.session_of_run(c, 7) == 1 and ta.session_of_run(c, 10) == 3
