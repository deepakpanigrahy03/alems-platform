"""
Unit tests for the campaign runner (acceptance tests 1 to 13 of the campaign runner design).

No hardware, no GPU, no sandbox: a fake watchdog, fake sessions, fake checks and a fake
clock stand in for the real ones. Each test name starts with its acceptance number.
"""
import json
import os
import sqlite3
import time

import pytest

from core.campaign import campaign_file as cf
from core.campaign import watchdog_client as wc
from core.campaign.checks import CheckContext, MemoryCheck, StallCheck
from core.campaign.completion import SessionState
from core.campaign.journal import Journal
from core.campaign.lock import TOKEN_ENV, LockHeld, MachineLock, hold_for_sequence
from core.campaign.retries import RetryBook
from core.campaign.runner import CampaignRunner
from core.campaign.store import CampaignStore
from core.campaign.verdicts import CheckResult, Phase, Verdict, combine, normalise, run_check
from core.database.schema import CREATE_CAMPAIGN_EVENTS, CREATE_CAMPAIGN_RUNS


# ------------------------------------------------------------------ fakes

class FakeClock(object):
    """Time moves only when the runner sleeps."""

    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def wall(self):
        return 1.7e9 + self.t

    def sleep(self, s):
        self.t += max(s, 0.001)


class FakeWatchdog(wc.WatchdogClient):
    """
    scripts: one list of statuses per supervise call; the last status repeats.
    after_stop: status returned once the runner has sent a stop command.
    Commands are idempotent by command_id, like the real protocol.
    """

    def __init__(self, scripts=None, after_stop=None):
        self.scripts, self.after_stop = list(scripts or []), after_stop or {"workload": wc.WORKLOAD_STOPPED}
        self.acks, self.executed, self.current, self.stopped = {}, [], [], False
        self.beats = 0

    def send(self, command_type, command_id, campaign_run_id, session_id, args):
        if command_id in self.acks:          # repeated command: first outcome, no new action
            return self.acks[command_id]
        self.executed.append((command_type, command_id, args))
        if command_type == "supervise":
            self.current, self.stopped = (self.scripts.pop(0) if self.scripts else [{"workload": wc.WORKLOAD_EXITED,
                                                                                     "exit_code": 0}]), False
        if command_type == "stop":
            self.stopped = True
        ack = wc.Ack(command_id, "accepted", "wd-1", len(self.executed), None)
        self.acks[command_id] = ack
        return ack

    def outcome(self, command_id):
        return self.acks.get(command_id)

    def status(self):
        if self.stopped:
            return dict(self.after_stop)
        if not self.current:
            return {"workload": wc.WORKLOAD_NONE, "start_conditions_met": True}
        return dict(self.current.pop(0) if len(self.current) > 1 else self.current[0], start_conditions_met=True)

    def events_since(self, seq):
        return []

    def beat(self, heartbeat):
        self.beats += 1

    def supervised(self):
        return [a["command"] for t, _, a in self.executed if t == "supervise"]


class FakeSessions(object):
    """complete: queue of completeness answers per plan path (last repeats)."""

    def __init__(self, complete):
        self.complete = {k: list(v) for k, v in complete.items()}
        self.ids = {p: i + 1 for i, p in enumerate(sorted(complete))}

    def latest_session(self, plan_abs, plan_given):
        return self.ids[plan_abs], "running"

    def is_complete(self, sid):
        plan = [p for p, i in self.ids.items() if i == sid][0]
        q = self.complete[plan]
        return (q.pop(0) if len(q) > 1 else q[0]), {"fake": True}


class ScriptedCheck(object):
    """A check returning scripted verdicts per phase (last repeats)."""

    def __init__(self, name, during=None, before=None):
        self.name, self.during, self.before = name, list(during or [Verdict.OK]), list(before or [Verdict.OK])

    def evaluate(self, phase, ctx):
        q = self.during if phase == Phase.DURING else self.before
        v = q.pop(0) if len(q) > 1 else q[0]
        return CheckResult(self.name, v, "scripted %s" % v.value)


class Writer(object):
    """Store writer stand-in: execute() on a sqlite connection, auto-commit."""

    def __init__(self, conn, fail=False):
        self.conn, self.fail = conn, fail

    def execute(self, sql, params):
        if self.fail:
            raise RuntimeError("store locked")
        self.conn.execute(sql, params)
        self.conn.commit()


def store_conn():
    conn = sqlite3.connect(":memory:")
    conn.executescript(CREATE_CAMPAIGN_RUNS)
    conn.executescript(CREATE_CAMPAIGN_EVENTS)
    return conn


@pytest.fixture
def sandbox(tmp_path):
    (tmp_path / "plans").mkdir()
    for n in ("a", "b"):
        (tmp_path / "plans" / ("%s.yaml" % n)).write_text("name: %s\n" % n)
    return tmp_path


def campaign(sandbox, text):
    p = sandbox / "campaign.yaml"
    p.write_text(text)
    return cf.load_campaign(str(p), str(sandbox))


TWO_PLANS = "campaign: demo\nmachine_profile: test_profile\nsteps:\n  - plan: plans/a.yaml\n  - plan: plans/b.yaml\n"


def make_runner(sandbox, cfg, wd, sessions, checks=None, ctx=None, store=None, retry=None, journal=None):
    journal = journal or Journal(str(sandbox / "run.jsonl"), "run-1")
    return CampaignRunner(cfg, journal, wd, checks or [], ctx or CheckContext(platform="linux"), sessions,
                          store=store, retry=retry or RetryBook(5, 20, 3, None), clock=FakeClock(), poll_s=5.0,
                          wait_max_s=600, log=lambda m: None)


def kinds(journal):
    return [r["kind"] for r in journal.read_all()]


def plans_of(cfg):
    return [s["plan"] for s in cfg["steps"] if s["kind"] == "plan"]


# ------------------------------------------------------------------ tests

def test_01_steps_in_order_and_never_rerun_after_restart(sandbox):
    cfg = campaign(sandbox, TWO_PLANS)
    a, b = plans_of(cfg)
    wd = FakeWatchdog()
    r = make_runner(sandbox, cfg, wd, FakeSessions({a: [True], b: [True]}))
    assert r.run() == "done"
    assert [c[-1] for c in wd.supervised()] == ["1", "2"]          # resume of session 1 (plan a), then 2 (plan b)
    wd2 = FakeWatchdog()
    r2 = make_runner(sandbox, cfg, wd2, FakeSessions({a: [True], b: [True]}), journal=r.journal)
    assert r2.run() == "done"
    assert wd2.supervised() == []                                   # finished steps are never rerun


def test_02_child_kill_recovered_and_interrupted_attempt_kept(sandbox):
    cfg = campaign(sandbox, TWO_PLANS.replace("  - plan: plans/b.yaml\n", ""))
    a, = plans_of(cfg)
    wd = FakeWatchdog([[{"workload": wc.WORKLOAD_EXITED, "exit_code": -9}],
                       [{"workload": wc.WORKLOAD_EXITED, "exit_code": 0}]])
    r = make_runner(sandbox, cfg, wd, FakeSessions({a: [False, True]}))
    assert r.run() == "done"
    recs = r.journal.read_all()
    assert len(wd.supervised()) == 2
    assert [x["exit_status"] for x in recs if x["kind"] == "completion_decided"] == [-9, 0]
    assert [x["cause"] for x in recs if x["kind"] == "recovery_counted"] == ["external_kill"]


def test_03_execution_stall_recovered(sandbox):
    cfg = campaign(sandbox, TWO_PLANS.replace("  - plan: plans/b.yaml\n", ""))
    a, = plans_of(cfg)
    beats = iter([0.0] + [1.7e9] * 50)    # first reading: no progress since the epoch (stale); then fresh
    ctx = CheckContext(platform="linux", now_wall=lambda: 1.7e9,
                       readers={"progress_heartbeat": lambda: {"last_progress_wall": next(beats)}})
    wd = FakeWatchdog([[{"workload": wc.WORKLOAD_RUNNING}], [{"workload": wc.WORKLOAD_EXITED, "exit_code": 0}]])
    r = make_runner(sandbox, cfg, wd, FakeSessions({a: [True]}), checks=[StallCheck()], ctx=ctx)
    assert r.run() == "done"
    recs = r.journal.read_all()
    assert [x["initiated_by"] for x in recs if x["kind"] == "stop_initiated"] == ["stall"]
    assert [x["cause"] for x in recs if x["kind"] == "recovery_counted"] == ["stall"]


@pytest.mark.parametrize("code", [0, 1])
def test_04_unexpected_exit_with_incomplete_session_stops(sandbox, code):
    cfg = campaign(sandbox, TWO_PLANS)
    a, b = plans_of(cfg)
    wd = FakeWatchdog([[{"workload": wc.WORKLOAD_EXITED, "exit_code": code}]])
    r = make_runner(sandbox, cfg, wd, FakeSessions({a: [False], b: [True]}))
    assert r.run() == "stopped"
    assert len(wd.supervised()) == 1                                # never restarts a plan that may have finished


def test_05_verdict_precedence_and_phase_table():
    ok, wait = CheckResult("a", Verdict.OK), CheckResult("b", Verdict.WAIT)
    stop, give = CheckResult("c", Verdict.STOP_AND_RESUME), CheckResult("d", Verdict.GIVE_UP)
    assert combine(Phase.DURING, [ok, stop, give]).verdict == Verdict.GIVE_UP
    assert combine(Phase.DURING, [ok, stop]).verdict == Verdict.STOP_AND_RESUME
    assert combine(Phase.BEFORE, [ok, wait]).verdict == Verdict.WAIT
    assert normalise(Phase.BEFORE, stop).verdict == Verdict.WAIT              # not applicable before: treated as wait
    assert normalise(Phase.DURING, wait).verdict == Verdict.GIVE_UP           # wait during a step is a check error
    assert combine(Phase.DURING, [wait]).reason.startswith("check error")


def test_06_check_exception_hang_or_unknown_verdict_gives_up():
    class Boom(object):
        name = "boom"

        def evaluate(self, phase, ctx):
            raise RuntimeError("bad reading")

    class Hang(object):
        name = "hang"

        def evaluate(self, phase, ctx):
            time.sleep(5)

    class Weird(object):
        name = "weird"

        def evaluate(self, phase, ctx):
            return CheckResult("weird", "degrade")

    for check in (Boom(), Weird()):
        assert run_check(check, Phase.DURING, None).verdict == Verdict.GIVE_UP
    res = run_check(Hang(), Phase.DURING, None, timeout_s=0.2)
    assert res.verdict == Verdict.GIVE_UP and "no answer" in res.reason


def test_07_journal_before_action_crash_points_recover_consistently(sandbox):
    cfg = campaign(sandbox, TWO_PLANS.replace("  - plan: plans/b.yaml\n", ""))
    a, = plans_of(cfg)
    # (a) crash after journalling a command, before sending it: the restart resends the SAME id once.
    j = Journal(str(sandbox / "a.jsonl"), "run-a")
    j.append("command_sent", command_id="cid-a", command_type="stop", session_id=1, args={})
    wd = FakeWatchdog()
    make_runner(sandbox, cfg, wd, FakeSessions({a: [True]}), journal=j).reconcile()
    assert [x[1] for x in wd.executed] == ["cid-a"]
    # (b) crash after the watchdog acted, before the outcome was journalled: query, never resend.
    j2 = Journal(str(sandbox / "b.jsonl"), "run-b")
    j2.append("command_sent", command_id="cid-b", command_type="stop", session_id=1, args={})
    wd2 = FakeWatchdog()
    wd2.send("stop", "cid-b", "run-b", 1, {})
    make_runner(sandbox, cfg, wd2, FakeSessions({a: [True]}), journal=j2).reconcile()
    assert len(wd2.executed) == 1
    assert [r["resolved_after_restart"] for r in j2.of_kind("command_outcome")] == ["queried"]
    # (c) crash after acting, before ingest: the restart ingests everything the journal holds.
    conn = store_conn()
    r3 = make_runner(sandbox, cfg, FakeWatchdog(), FakeSessions({a: [True]}), journal=j2,
                     store=CampaignStore(Writer(conn)))
    r3.reconcile()
    seqs = [s for (s,) in conn.execute("SELECT seq FROM campaign_events ORDER BY seq")]
    assert seqs == [r["seq"] for r in j2.read_all()]


def test_08_ingest_is_idempotent_and_survives_store_outage(sandbox):
    j = Journal(str(sandbox / "i.jsonl"), "run-i")
    for k in ("campaign_start", "step_start", "stop_initiated"):
        j.append(k, step_id="01-plan", initiated_by="memory" if k == "stop_initiated" else None)
    conn = store_conn()
    st = CampaignStore(Writer(conn))
    st.ingest(j.read_all())
    st.ingest(j.read_all())
    assert conn.execute("SELECT COUNT(*) FROM campaign_events").fetchone()[0] == 3
    assert conn.execute("SELECT initiated_by FROM campaign_events WHERE seq = 3").fetchone()[0] == "memory"
    assert conn.execute("SELECT exit_status FROM campaign_events WHERE seq = 1").fetchone()[0] is None   # NULL, not 0
    cfg = campaign(sandbox, TWO_PLANS.replace("  - plan: plans/b.yaml\n", ""))
    a, = plans_of(cfg)
    down = make_runner(sandbox, cfg, FakeWatchdog(), FakeSessions({a: [True]}), store=CampaignStore(Writer(conn, True)))
    assert down.run() == "done"          # a store outage never stops the campaign; the journal keeps the events


@pytest.mark.parametrize("text,msg", [
    ("campaign: x\nmachine_profile: p\nsteps:\n  - plan: ../outside.yaml\n", "outside the sandbox"),
    ("campaign: x\nmachine_profile: p\nsteps:\n  - plan: /etc/passwd\n", "outside the sandbox"),
    ("campaign: x\nmachine_profile: p\nsteps:\n  - plan: plans/a.yaml\nretries: {per_plan: -1}\n", "per_plan"),
    ("campaign: x\nmachine_profile: p\nsteps:\n  - degrade: {}\n", "exactly one of"),
    ("campaign: x\nsteps:\n  - plan: plans/a.yaml\n", "machine_profile"),
    ("campaign: x\nmachine_profile: p\nsteps: []\nextra: 1\n", "unknown keys"),
])
def test_09_schema_and_path_errors_refuse_the_campaign(sandbox, text, msg):
    with pytest.raises(cf.CampaignFileError) as e:
        campaign(sandbox, text)
    assert msg in str(e.value)


def test_09b_snapshot_detects_changed_inputs(sandbox, tmp_path):
    cfg = campaign(sandbox, TWO_PLANS)
    manifest = cf.make_snapshot(cfg, str(tmp_path / "snap"))
    assert cf.changed_inputs(manifest) == []
    (sandbox / "plans" / "a.yaml").write_text("name: changed\n")
    assert cf.changed_inputs(manifest) == [str((sandbox / "plans" / "a.yaml").resolve())]


def test_10_lock_race_only_one_runs(tmp_path, monkeypatch):
    path = str(tmp_path / "machine.lock")
    first = MachineLock(path)
    first.acquire("alems campaign run demo")
    with pytest.raises(LockHeld):
        MachineLock(path).acquire("alems campaign run other")
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    assert "holds the machine lock" in hold_for_sequence(path=path)      # direct `alems sequence` is refused
    monkeypatch.setenv(TOKEN_ENV, first.token)
    assert hold_for_sequence(path=path) is None                          # the runner's own child is let through
    first.release()
    monkeypatch.delenv(TOKEN_ENV)
    assert hold_for_sequence(path=path) is None                          # free again


def test_11_runner_initiated_sigterm_recorded_with_its_reason(sandbox):
    cfg = campaign(sandbox, TWO_PLANS.replace("  - plan: plans/b.yaml\n", ""))
    a, = plans_of(cfg)
    mem = iter([{"available_pct": 80.0}, {"available_pct": 5.0}] + [{"available_pct": 80.0}] * 50)   # before ok, during low
    ctx = CheckContext(platform="linux", readers={"memory": lambda: next(mem)})
    wd = FakeWatchdog([[{"workload": wc.WORKLOAD_RUNNING}], [{"workload": wc.WORKLOAD_EXITED, "exit_code": 0}]],
                      after_stop={"workload": wc.WORKLOAD_EXITED, "exit_code": -15})
    r = make_runner(sandbox, cfg, wd, FakeSessions({a: [True]}), checks=[MemoryCheck()], ctx=ctx)
    assert r.run() == "done"
    recs = r.journal.read_all()
    ks = kinds(r.journal)
    stop_at = ks.index("stop_initiated")
    assert recs[stop_at]["initiated_by"] == "memory"
    assert recs[stop_at + 1]["kind"] == "command_sent" and recs[stop_at + 1]["command_type"] == "stop"   # reason first
    assert "external_signal" not in ks
    assert [x["cause"] for x in recs if x["kind"] == "recovery_counted"] == ["memory"]


def test_12_retry_counting_and_thermal_not_counted(sandbox):
    book = RetryBook(per_plan=2, per_campaign=3)
    assert book.record_failure("p1", "stall") is None
    assert book.record_failure("p1", "memory") is None
    assert "per-plan" in book.record_failure("p1", "stall")             # 3rd recovery of one plan > 2
    book2 = RetryBook(per_plan=5, per_campaign=1)
    book2.record_failure("p1", "stall")
    assert "per-campaign" in book2.record_failure("p2", "stall")
    cfg = campaign(sandbox, TWO_PLANS.replace("  - plan: plans/b.yaml\n", ""))
    a, = plans_of(cfg)
    thermal = [{"workload": wc.WORKLOAD_STOPPED_THERMAL}]
    wd = FakeWatchdog([thermal, thermal, [{"workload": wc.WORKLOAD_EXITED, "exit_code": 0}]])
    r = make_runner(sandbox, cfg, wd, FakeSessions({a: [True]}), retry=RetryBook(1, 1, thermal_max=5))
    assert r.run() == "done"
    assert r.retry.campaign_failures == 0 and len(r.retry.thermal_times) == 2
    assert [t for t, _, _ in wd.executed].count("resume") == 2           # the runner asks the watchdog to resume
    wd_hot = FakeWatchdog([thermal] * 4)
    r_hot = make_runner(sandbox, cfg, wd_hot, FakeSessions({a: [False]}), retry=RetryBook(1, 1, thermal_max=2),
                        journal=Journal(str(sandbox / "hot.jsonl"), "run-hot"))
    assert r_hot.run() == "paused_for_review" and r_hot.retry.campaign_failures == 0


def test_13_completion_decided_from_session_state(sandbox, tmp_path):
    cfg = campaign(sandbox, TWO_PLANS.replace("  - plan: plans/b.yaml\n", ""))
    a, = plans_of(cfg)
    wd = FakeWatchdog([[{"workload": wc.WORKLOAD_EXITED, "exit_code": 1}]])
    r = make_runner(sandbox, cfg, wd, FakeSessions({a: [True]}))
    assert r.run() == "done"                                            # non-zero exit, complete session: complete
    db = str(tmp_path / "store.db")
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE energy_validation_seq_sessions (session_id INTEGER PRIMARY KEY, plan_path TEXT, status TEXT);
        CREATE TABLE energy_validation_seq_steps (step_id INTEGER PRIMARY KEY, session_id INTEGER, planned_index INTEGER);
        INSERT INTO energy_validation_seq_sessions VALUES (7, '/p.yaml', 'running');
        INSERT INTO energy_validation_seq_steps VALUES (1, 7, 0), (2, 7, 1);
    """)                                                                # steps hold the plan, not progress (real schema)
    con.commit()
    ss = SessionState(db)
    assert ss.latest_session("/p.yaml", "p.yaml") == (7, "running")
    assert ss.is_complete(7)[0] is False                                # session still running: incomplete
    con.execute("UPDATE energy_validation_seq_sessions SET status = 'completed' WHERE session_id = 7")
    con.commit()
    assert ss.is_complete(7) == (True, {"session": 7, "session_status": "completed"})
    assert ss.is_complete(99)[0] is False                               # unknown session: incomplete


def test_example_campaign_file_is_valid(tmp_path):
    """The example kept in the repo must always pass the schema check."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = os.path.join(here, "config", "examples", "campaigns", "example_campaign.yaml")
    (tmp_path / "sequence_plans").mkdir()
    for n in (1, 2):
        (tmp_path / "sequence_plans" / ("example_block_%d.yaml" % n)).write_text("name: x\n")
    (tmp_path / "campaigns").mkdir()
    dst = tmp_path / "campaigns" / "example_campaign.yaml"
    dst.write_text(open(src).read())
    cfg = cf.load_campaign(str(dst), str(tmp_path))
    assert [s["kind"] for s in cfg["steps"]] == ["server", "plan", "wait", "plan"]
    assert cfg["retries"] == {"per_plan": 5, "per_campaign": 20}
