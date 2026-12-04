"""Goal-level resume: after a stop, a session plan runs only the goals not finished before."""
import sqlite3
import types

from core.execution.session_plan import finished_goal_counts
from extensions.thermal_exposure.pacing import BackToBack

TASKS = ["t%02d" % i for i in range(15)]
PARAMS = {"goals": TASKS, "workflows": ["linear", "agentic"], "repeats": 1, "seed": 1203}


def _drive(params, resume_done=None):
    """Run the plan with fake outcomes; list of (task, workflow, slot) in execution order."""
    p = BackToBack()
    p.start(dict(params), {"tasks": params["goals"], "providers": ["p"], "recorder": None,
                           "resume_done": resume_done or {}})
    history, ran = [], []
    for _ in range(1000):
        s = p.next_step(history)
        if s.kind == "done":
            break
        if s.kind == "goal":
            ran.append((s.task_id, s.workflow, s.meta["slot"]))
        history.append(types.SimpleNamespace(step=s, goal_ids=[1], run_ids=[1], success=True,
                                             first_run_start_ns=None, last_run_end_ns=None,
                                             step_start_utc_ns=None, end_utc_ns=None,
                                             planned_s=0, actual_s=0))
    return ran


def _counts(items):
    out = {}
    for t, w, _ in items:
        out[(t, w)] = out.get((t, w), 0) + 1
    return out


def test_fresh_start_unchanged():
    ran = _drive(PARAMS)
    assert [s for _, _, s in ran] == list(range(1, 31))
    assert len(set((t, w) for t, w, _ in ran)) == 30


def test_stop_after_slot_11_resumes_at_12_and_never_repeats():
    full = _drive(PARAMS)
    resumed = _drive(PARAMS, _counts(full[:11]))
    assert resumed == full[11:]                      # slots 12..30, same goals, original numbers
    assert [s for _, _, s in resumed] == list(range(12, 31))
    both = full[:11] + resumed
    assert sorted(both) == sorted(full) and len(set(both)) == 30   # every goal exactly once


def test_goal_cut_off_mid_run_runs_again():
    full = _drive(PARAMS)
    resumed = _drive(PARAMS, _counts(full[:11]))    # slot 12 had no finish time: not counted
    assert resumed[0] == full[11]


def test_two_stops_in_one_session():
    full = _drive(PARAMS)
    first, second = _counts(full[:5]), _counts(full[5:11])
    merged = dict(first)
    for k, v in second.items():
        merged[k] = merged.get(k, 0) + v
    assert _drive(PARAMS, merged) == full[11:]


def test_repeats_drop_only_finished_occurrences():
    params = dict(PARAMS, goals=TASKS[:3], repeats=2)
    full = _drive(params)
    assert _drive(params, _counts(full[:7])) == full[7:]


def _store():
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE energy_validation_seq_attempts (attempt_id INTEGER PRIMARY KEY, step_id, execution_status, reason_code);
    CREATE TABLE energy_validation_seq_attempt_runs (attempt_id, run_id, child_seq, rep_num, workflow_type);
    CREATE TABLE goal_attempt (attempt_id INTEGER PRIMARY KEY, goal_id, run_id);
    CREATE TABLE goal_execution (goal_id INTEGER PRIMARY KEY, task_id, workflow_type, finished_at);
    """)
    return c


def test_store_counts_finished_goals_of_interrupted_attempts_of_same_step():
    c = _store()
    c.execute("INSERT INTO energy_validation_seq_attempts VALUES (1, 7, 'interrupted', 'thermal_stop')")
    c.execute("INSERT INTO energy_validation_seq_attempts VALUES (2, 7, 'running', NULL)")
    c.execute("INSERT INTO energy_validation_seq_attempts VALUES (3, 8, 'interrupted', 'thermal_stop')")
    rows = [(10, "a", "linear", "x"), (11, "a", "agentic", "x"), (12, "b", "linear", None),   # 12 cut off
            (13, "c", "linear", "x")]                                                          # other step
    for gid, t, w, fin in rows:
        c.execute("INSERT INTO goal_execution VALUES (?, ?, ?, ?)", (gid, t, w, fin))
        c.execute("INSERT INTO goal_attempt (goal_id, run_id) VALUES (?, ?)", (gid, gid + 100))
    for aid, gid in ((1, 10), (1, 11), (1, 12), (3, 13)):
        c.execute("INSERT INTO energy_validation_seq_attempt_runs VALUES (?, ?, 0, 1, 'x')", (aid, gid + 100))
    c.execute("INSERT INTO goal_attempt (goal_id, run_id) VALUES (10, 199)")   # a retry run of goal 10
    c.execute("INSERT INTO energy_validation_seq_attempt_runs VALUES (1, 199, 1, 1, 'x')")
    assert finished_goal_counts(c, 2) == {("a", "linear"): 1, ("a", "agentic"): 1}
    assert finished_goal_counts(c, None) == {}
