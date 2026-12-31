"""
The campaign runner loop (orchestration authority).

For each step: checks before_step (all must be ok; wait holds the step); start the step
under the watchdog; poll checks during_step every poll_s seconds (orchestration only); on a
watchdog or check stop, recover by the retry rules; on child exit, decide completion from
the sequencer's session state, not from the exit code alone.

The runner never samples temperature and never decides a thermal stop. Every critical
transition is journalled (and fsynced) before it happens; the store is filled from the
journal idempotently. On start the runner reconciles: journal, sequencer sessions, watchdog
state and commands with no recorded outcome, before taking any step.
"""
import os
import time
from typing import Any, Callable, Dict, List, Optional

from core.campaign import watchdog_client as wc
from core.campaign.completion import sequence_command
from core.campaign.journal import pending_commands
from core.campaign.store import try_ingest
from core.campaign.verdicts import Phase, Verdict, combine, run_checks

DEFAULT_POLL_S = 5.0
DEFAULT_WAIT_MAX_S = 6 * 3600.0     # no before-step wait lasts forever
DEFAULT_STOP_WAIT_S = 300.0         # how long to wait for the watchdog to confirm a stop
SIGKILL_CODES = (-9, 137)
SIGTERM_CODES = (-15, 143)
CHECK_CAUSE = {"memory": "memory", "stall": "stall", "model_server": "server"}


class RealClock(object):
    """Wall and monotonic time plus sleep; replaced by a fake clock in tests."""

    def monotonic(self):
        return time.monotonic()

    def wall(self):
        return time.time()

    def sleep(self, s):
        time.sleep(s)


class CampaignRunner(object):
    """Runs one campaign run; all collaborators are injected."""

    def __init__(self, cfg, journal, client, checks, ctx, sessions, lifecycle=None, store=None, retry=None,
                 clock=None, poll_s=DEFAULT_POLL_S, wait_max_s=DEFAULT_WAIT_MAX_S, child_env=None,
                 status_writer=None, log=None, inputs_changed=None, sandbox=None):
        # type: (Dict[str, Any], Any, Any, List[Any], Any, Any, Any, Any, Any, Any, float, float, Optional[Dict[str, str]], Optional[Callable], Optional[Callable], Optional[Callable]) -> None
        self.cfg, self.journal, self.client, self.checks, self.ctx = cfg, journal, client, checks, ctx
        self.sessions, self.lifecycle, self.store, self.retry = sessions, lifecycle, store, retry
        self.clock = clock or RealClock()
        self.poll_s, self.wait_max_s, self.child_env = poll_s, wait_max_s, child_env or {}
        self.status_writer = status_writer or (lambda status: None)
        self.inputs_changed = inputs_changed or (lambda: [])   # frozen configuration: a change on disk stops the campaign
        self.log = log or (lambda msg: print("[%s] campaign: %s" % (time.strftime("%H:%M:%S"), msg), flush=True))
        self.sandbox = sandbox   # the child is started inside it, so alems resolves this sandbox's store
        self.done_steps = set()  # type: set
        self.flags = set()  # type: set
        self.step_id = None  # type: Optional[str]
        self.watchdog_seq = 0
        self.attach_running = False
        self.needs_resume = False
        self.ingested_seq = 0
        self.last_status = {}  # type: Dict[str, Any]
        self.last_memory_pct = None  # type: Optional[float]

    # ---------------------------------------------------------------- top level

    def run(self):
        # type: () -> str
        """Run every unfinished step. Returns the final state: done, stopped or paused_for_review."""
        self.reconcile()
        self._redo_after_boot()       # 46.31: server and gate steps from before the last boot run again
        self._restore_calibration()   # a continued run skips its finished calibrate_gate step
        for step in self.cfg["steps"]:
            if step["step_id"] in self.done_steps:
                self.log("step %s already finished; not rerun" % step["step_id"])
                continue
            self.step_id = step["step_id"]
            self.journal.append("step_start", step_id=self.step_id, step=step)
            state, reason = self._run_step(step)
            self._ingest()
            if state != "done":
                return self.finish(state, reason)
            self.journal.append("step_done", step_id=self.step_id)
            self.done_steps.add(self.step_id)
        return self.finish("done", "all steps finished")

    def _run_step(self, step):
        kind = step["kind"]
        if kind == "plan":
            return self._run_plan(step)
        if kind == "server":
            return self._run_server(step)
        if kind == "calibrate_gate":
            return self._run_calibrate(step)
        return self._run_wait(step)

    def finish(self, state, reason):
        # type: (str, str) -> str
        """Journal the end, fill the store, write the final status."""
        self.journal.append("campaign_end", final_state=state, reason=reason, flags=sorted(self.flags))
        self._ingest()
        self._status(state)
        self.log("campaign %s: %s" % (state, reason))
        return state

    # ---------------------------------------------------------------- reconciliation

    def reconcile(self):
        # type: () -> None
        """Rebuild state from the journal and the watchdog before any step runs."""
        records = self.journal.read_all()
        self.done_steps = {r["step_id"] for r in records if r.get("kind") == "step_done"}
        if self.retry is not None:
            self.retry.replay(records)
        for r in records:
            if r.get("kind") == "watchdog_event":
                self.watchdog_seq = max(self.watchdog_seq, r.get("watchdog_seq") or 0)
            if r.get("kind") == "flag":
                self.flags.add(r["flag"])
        for cmd in pending_commands(records):
            self._resolve_pending(cmd)
        status = self.client.status()
        self.attach_running = status.get("workload") == wc.WORKLOAD_RUNNING
        self.journal.append("reconciled", done_steps=sorted(self.done_steps), watchdog_status=status,
                            attach_running=self.attach_running)
        self._ingest()

    def _resolve_pending(self, cmd):
        # type: (Dict[str, Any]) -> None
        """Ask the watchdog first; resend with the same command_id only if it never saw the command."""
        ack = self.client.outcome(cmd["command_id"])
        how = "queried"
        if ack is None:
            ack = self.client.send(cmd["command_type"], cmd["command_id"], self.journal.campaign_run_id,
                                   cmd.get("session_id"), cmd.get("args") or {})
            how = "resent_same_id"
        self.journal.append("command_outcome", command_id=cmd["command_id"], command_type=cmd["command_type"],
                            outcome=ack.outcome if ack else None, resolved_after_restart=how,
                            watchdog_id=ack.watchdog_id if ack else None, watchdog_seq=ack.watchdog_seq if ack else None)

    # ---------------------------------------------------------------- commands

    def _issue(self, command_type, session_id, args):
        # type: (str, Optional[int], Dict[str, Any]) -> Optional[wc.Ack]
        """Journal (fsync) the command, send it, journal its outcome."""
        cid = wc.new_command_id()
        self.journal.append("command_sent", command_id=cid, command_type=command_type, step_id=self.step_id,
                            session_id=session_id, args=args)
        ack = self.client.send(command_type, cid, self.journal.campaign_run_id, session_id, args)
        if ack is None:
            self.journal.append("command_uncertain", command_id=cid, command_type=command_type, step_id=self.step_id)
            return None
        self.journal.append("command_outcome", command_id=cid, command_type=command_type, outcome=ack.outcome,
                            watchdog_id=ack.watchdog_id, watchdog_seq=ack.watchdog_seq, step_id=self.step_id)
        return ack

    def _stop(self, initiated_by, reason, session_id):
        # type: (str, str, Optional[int]) -> None
        """Record why the runner initiated a stop BEFORE asking the watchdog to stop the workload."""
        self.journal.append("stop_initiated", step_id=self.step_id, initiated_by=initiated_by, reason=reason)
        self._issue("stop", session_id, {"reason": reason, "initiated_by": initiated_by})

    # ---------------------------------------------------------------- checks and waiting

    def _wait_before(self):
        # type: () -> Optional[str]
        """Hold until all before_step checks are ok. Returns a give_up reason, or None to go on."""
        deadline, last = self.clock.monotonic() + self.wait_max_s, None
        while True:
            changed = self.inputs_changed()
            if changed:
                return "input files changed after start: %s" % ", ".join(changed)
            result = combine(Phase.BEFORE, run_checks(self.checks, Phase.BEFORE, self.ctx))
            if result.verdict == Verdict.OK:
                return None
            if result.reason != last:
                self.journal.append("check_hold", step_id=self.step_id, check=result.check,
                                    verdict=result.verdict.value, reason=result.reason, raw=result.raw)
                last = result.reason
            if result.verdict == Verdict.GIVE_UP:
                return "%s: %s" % (result.check, result.reason)
            if self.clock.monotonic() > deadline:
                return "waited more than %.0f s before %s: %s" % (self.wait_max_s, self.step_id, result.reason)
            self._status("waiting: %s" % result.reason)
            self.clock.sleep(self.poll_s)

    def _during(self, session_id):
        # type: (Optional[int]) -> Optional[Dict[str, Any]]
        """One round of during_step checks. Returns an action dict, or None to continue."""
        changed = self.inputs_changed()
        if changed:
            reason = "input files changed after start: %s" % ", ".join(changed)
            self._stop("campaign_end", reason, session_id)
            return {"verdict": Verdict.GIVE_UP, "initiated_by": "campaign_end", "reason": reason}
        results = run_checks(self.checks, Phase.DURING, self.ctx)
        self.last_memory_pct = next((r.raw.get("available_pct") for r in results if r.check == "memory"), None)
        result = combine(Phase.DURING, results)
        if result.raw.get("measurement_degraded") and "measurement_degraded" not in self.flags:
            self.flags.add("measurement_degraded")
            self.journal.append("flag", flag="measurement_degraded", step_id=self.step_id, raw=result.raw)
        if result.verdict == Verdict.OK:
            return None
        cause = CHECK_CAUSE.get(result.check, result.check)
        self.journal.append("check_stop", step_id=self.step_id, check=result.check, verdict=result.verdict.value,
                            reason=result.reason, raw=result.raw)
        self._stop(cause, result.reason, session_id)
        return {"verdict": result.verdict, "initiated_by": cause, "reason": result.reason}

    # ---------------------------------------------------------------- plan steps

    def _run_plan(self, step):
        # type: (Dict[str, Any]) -> tuple
        """Run one plan until its session is complete, recovering by the retry rules."""
        while True:
            reason = self._wait_before()
            if reason:
                return "stopped", reason
            reason = self._gate_wait()   # heatguard campaigns: cool to resume level, then the start gate
            if reason:
                return "paused_for_review", reason
            sid, sstatus = self.sessions.latest_session(step["plan"], step["plan_given"])
            if not self.attach_running:
                failed = self._launch(step, sid, sstatus)
                if failed:
                    return "stopped", failed
            self.attach_running = False
            result = self._monitor(sid)
            state, reason = self._after(step, result)
            if state != "retry":
                return state, reason

    def _launch(self, step, sid, sstatus):
        # type: (Dict[str, Any], Optional[int], Optional[str]) -> Optional[str]
        """Ask the watchdog to supervise the sequencer command. Returns a failure reason or None."""
        if self.needs_resume:
            self._issue("resume", sid, {"after": "thermal_stop"})
            self.needs_resume = False
        cmd = sequence_command(step["plan"], sid, sstatus, self.sandbox)
        self.journal.append("attempt_start", step_id=self.step_id, command=cmd, session_id=sid)
        ack = self._issue("supervise", sid, {"command": cmd, "env": self.child_env, "plan": step["plan"]})
        if ack is None or ack.outcome not in ("accepted", "done"):
            return "watchdog did not accept the workload (%s)" % (ack.outcome if ack else "no answer")
        return None

    def _monitor(self, sid):
        # type: (Optional[int]) -> Dict[str, Any]
        """Watch the workload until it exits, is stopped, or the campaign must end."""
        action, stop_deadline = None, None  # type: Optional[Dict[str, Any]], Optional[float]
        while True:
            status = self.client.status()
            self._link_watchdog_events()
            w = status.get("workload")
            if w in (wc.WORKLOAD_EXITED, wc.WORKLOAD_STOPPED, wc.WORKLOAD_NONE):
                return dict(action or {}, workload=w, exit_code=status.get("exit_code"))
            if w == wc.WORKLOAD_STOPPED_THERMAL:
                return dict(action or {}, workload=w, thermal=True, watchdog_reason=status.get("reason"))
            if w == wc.WORKLOAD_PAUSED:
                return dict(action or {}, workload=w, paused=True, watchdog_reason=status.get("reason"))
            if action is None:
                action = self._during(sid)
                if action is not None:
                    stop_deadline = self.clock.monotonic() + DEFAULT_STOP_WAIT_S
            elif self.clock.monotonic() > stop_deadline:
                return dict(action, workload=w, verdict=Verdict.GIVE_UP,
                            reason="watchdog did not confirm the stop in %.0f s" % DEFAULT_STOP_WAIT_S)
            self._status("running", status)
            self.clock.sleep(self.poll_s)

    def _after(self, step, res):
        # type: (Dict[str, Any], Dict[str, Any]) -> tuple
        """Decide what follows one attempt: done, retry, stopped or paused_for_review."""
        self.journal.append("attempt_end", step_id=self.step_id, result={k: (v.value if isinstance(v, Verdict) else v)
                                                                          for k, v in res.items()})
        if res.get("paused"):
            return "paused_for_review", "watchdog in PAUSED_ALERT: %s" % res.get("watchdog_reason")
        if res.get("thermal"):
            return self._thermal()
        if res.get("verdict") == Verdict.GIVE_UP:
            return "stopped", res["reason"]
        if res.get("verdict") == Verdict.STOP_AND_RESUME:
            return self._count_failure(res["initiated_by"], res["reason"])
        return self._exited(step, res.get("exit_code"))

    def _thermal(self):
        # type: () -> tuple
        """A watchdog thermal stop: counted on its own, never a failure."""
        self.journal.append("thermal_interruption", step_id=self.step_id, initiated_by="watchdog_thermal")
        if self.store is not None:              # 46.32: the stopped goal must not stay running
            try:
                self.store.close_running_attempts("heat_stop")
                self.journal.append("attempts_closed", step_id=self.step_id, abort_reason="heat_stop")
            except Exception as e:
                self.log("closing running attempts after the heat stop failed: %s" % e)
        rec = self.journal.append("thermal_counted", step_id=self.step_id)
        why = self.retry.record_thermal(rec["wall_ns"] / 1e9) if self.retry else None
        if why:
            return "paused_for_review", why
        self.needs_resume = True
        return "retry", "thermal stop"

    def _count_failure(self, cause, reason):
        # type: (str, str) -> tuple
        """Count one failure recovery; stop the campaign at the limit."""
        self.journal.append("recovery_counted", step_id=self.step_id, cause=cause, reason=reason)
        why = self.retry.record_failure(self.step_id, cause) if self.retry else None
        if why:
            return "stopped", why
        return "retry", reason

    def _exited(self, step, code):
        # type: (Dict[str, Any], Optional[int]) -> tuple
        """The workload ended by itself: completion comes from the session state."""
        sid, _ = self.sessions.latest_session(step["plan"], step["plan_given"])
        complete, facts = self.sessions.is_complete(sid) if sid is not None else (False, {"session": None})
        self.journal.append("completion_decided", step_id=self.step_id, session_id=sid, exit_status=code,
                            complete=complete, facts=facts)
        if complete:
            return "done", "session %s complete (exit %s)" % (sid, code)
        if code == 0:
            return "stopped", "exit 0 but session %s is incomplete" % sid
        if code in SIGKILL_CODES or code in SIGTERM_CODES:
            cause = "external_kill" if code in SIGKILL_CODES else "external_terminate"
            self.journal.append("external_signal", step_id=self.step_id, initiated_by=cause, exit_status=code,
                                memory=self._memory_now())
            return self._count_failure(cause, "%s (exit %s) with incomplete session" % (cause, code))
        return "stopped", "unexpected exit %s with incomplete session %s" % (code, sid)

    def _memory_now(self):
        # type: () -> Optional[Dict[str, Any]]
        """Memory readings at the moment of an external kill (a memory kill is only suspected if they support it)."""
        if "memory" not in self.ctx.readers:
            return None
        try:
            return self.ctx.read("memory")
        except Exception as e:
            return {"error": str(e)}

    # ---------------------------------------------------------------- server and wait steps

    def _run_server(self, step):
        # type: (Dict[str, Any]) -> tuple
        """Start or switch the server: verify first (finds the real state after a crash), else drain, stop, start, verify."""
        if self.lifecycle is None:
            return "stopped", "no server actions configured for engine %s" % step["engine"]
        ok, raw = self.lifecycle.verify(step["model"])
        self.journal.append("server_verified", step_id=self.step_id, model=step["model"], answers=ok, raw=raw)
        if ok:
            return "done", "expected model already answers"
        for action in ("drain", "stop", "start"):
            self.journal.append("server_action", step_id=self.step_id, action=action, engine=step["engine"],
                                model=step["model"])
            good, detail = self._server_action(action, step)
            self.journal.append("server_action_result", step_id=self.step_id, action=action, ok=good, detail=detail)
            if not good:
                return "stopped", "server %s failed: %s" % (action, detail)
        ok, raw = self.lifecycle.verify(step["model"])
        if ok:
            return "done", "server switched"
        good, detail = self.lifecycle.recover(self.cfg.get("server_recovery"), step["engine"], step["model"],
                                              step.get("settings"))
        self.journal.append("server_recover", step_id=self.step_id, ok=good, detail=detail)
        return ("done", detail) if good else ("stopped", detail)

    def _server_action(self, action, step):
        if action == "drain":
            return self.lifecycle.drain(float(self.ctx.settings.get("drain_timeout_s", 600)))
        if action == "stop":
            return self.lifecycle.stop()
        return self.lifecycle.start(step["engine"], step["model"], step.get("settings"))

    def _run_wait(self, step):
        # type: (Dict[str, Any]) -> tuple
        """Wait a fixed time (heartbeat kept fresh), or until the checks pass."""
        if step.get("until_checks"):
            reason = self._wait_before()
            return ("stopped", reason) if reason else ("done", "checks passed")
        end = self.clock.monotonic() + float(step["seconds"])
        while self.clock.monotonic() < end:
            self._status("wait step")
            self.clock.sleep(min(self.poll_s, max(0.0, end - self.clock.monotonic())))
        return "done", "waited %s s" % step["seconds"]

    # ---------------------------------------------------------------- housekeeping

    def _link_watchdog_events(self):
        # type: () -> None
        """Journal new watchdog events by their own identity (watchdog_id, seq): linked, never renumbered."""
        for ev in self.client.events_since(self.watchdog_seq):
            self.watchdog_seq = max(self.watchdog_seq, ev.get("seq", 0))
            self.journal.append("watchdog_event", step_id=self.step_id, watchdog_id=ev.get("watchdog_id"),
                                watchdog_seq=ev.get("seq"), watchdog_kind=ev.get("kind"))

    def _ingest(self):
        # type: () -> None
        """Send journal records not yet in the store (idempotent; a failure is retried later)."""
        new = [r for r in self.journal.read_all() if r["seq"] > self.ingested_seq]
        if new and try_ingest(self.store, new, self.log):
            self.ingested_seq = new[-1]["seq"]

    def _status(self, state, watchdog_status=None):
        # type: (str, Optional[Dict[str, Any]]) -> None
        """Runner heartbeat for the watchdog and the status file for `alems campaign status`."""
        ws = watchdog_status or {}
        self.client.beat({"state": state, "step_id": self.step_id, "journal_seq": self.journal.seq, "pid": os.getpid()})
        retries = None
        if self.retry is not None:
            retries = {"plan": self.retry.plan_failures.get(self.step_id, 0), "campaign": self.retry.campaign_failures,
                       "thermal": len(self.retry.thermal_times)}
        self.last_status = {"state": state, "step_id": self.step_id, "retries": retries, "journal_seq": self.journal.seq,
                            "free_mem_pct": self.last_memory_pct, "hottest_c": ws.get("hottest_c"), "child_pid": ws.get("pid"),
                            "watchdog_state": ws.get("state"), "flags": sorted(self.flags), "wall": self.clock.wall()}
        self.status_writer(self.last_status)


# ---------------------------------------------------------------------------
# Start gate and calibration (spec 46.12). Attached to CampaignRunner below so
# the class body keeps its original layout; gate.py holds the logic and tests.
# Only active under settings.guard = heatguard; other guards keep the old path.
# ---------------------------------------------------------------------------
from core.campaign import gate as _gate


def _hg_api(self):
    # type: () -> Any
    """heatguard.api when this campaign runs under heatguard, else None."""
    if getattr(self.client, "guard_off", True) or not getattr(self.client, "bin", None):
        return None
    try:
        from heatguard import api
        return api
    except ImportError as e:   # cmd_campaign already refused a missing heatguard
        self.log("heatguard api unavailable: %s" % e)
        return None


def _note(self, kind, **fields):
    # type: (str, Any) -> None
    """Journal a gate event and show it in status."""
    self.journal.append(kind, step_id=self.step_id, **fields)
    self._status("%s: %s" % (kind, fields))
    self.log("%s %s" % (kind, fields))   # visible in the campaign output, not only the journal


def _gate_settings(self):
    # type: () -> Dict[str, Any]
    s = dict(_gate.GATE_DEFAULTS)
    s.update({k: v for k, v in (self.cfg.get("settings") or {}).items()
              if k in ("gate", "margin_c", "hold_s", "resume_hold_s", "gate_policy", "max_gate_wait_s")})
    return s


def _run_calibrate(self, step):
    # type: (Dict[str, Any]) -> tuple
    """calibrate_gate step: measure the loaded idle for the plans that follow."""
    api = self._hg_api()
    if api is None:
        return "done", "calibrate_gate skipped: campaign not under heatguard"
    res = _gate.calibrate(api, self.clock, step["settle_s"], step["measure_s"], step["interval_s"])
    self.journal.append("gate_calibrated", step_id=self.step_id, **res)
    self.log("gate_calibrated %s" % res)
    if not res["ok"]:
        return "paused_for_review", res["reason"]
    self.calibrated_idle_c = res["idle_c"]
    self.calibrated_idle_gpu_w = res.get("idle_gpu_w")
    _apply_idle_power(self)
    return "done", "loaded idle %.1f C (spread %.1f, n %d)" % (res["idle_c"], res["spread_c"], res["n"])


def _gate_wait(self):
    # type: () -> Optional[str]
    """Before a launch: log levels, cool to resume level after a stop, then pass the gate."""
    api = self._hg_api()
    if api is None:
        return None
    try:
        levels = api.levels()
    except Exception as e:   # no levels: the gate cannot be decided, hold (fail closed)
        return "heatguard levels unavailable: %s" % e
    self.journal.append("levels_logged", step_id=self.step_id, levels=levels)
    s = self._gate_settings()
    if self.needs_resume and levels.get("resume_max_c") is not None:
        why = _gate.wait_for(api, self.clock, float(levels["resume_max_c"]), s["resume_hold_s"],
                             self._note, s.get("max_gate_wait_s"))
        if why:
            return why
    manual = s.get("gate") if isinstance(s.get("gate"), (int, float)) else None
    if s.get("gate") is None:
        manual = levels.get("start_cap_c")   # no gate chosen: heatguard's own start cap
    idle = getattr(self, "calibrated_idle_c", None)
    gate_c, source = _gate.gate_value(levels, idle, s["margin_c"], manual)
    if gate_c is None:
        return source
    self.journal.append("gate_decided", step_id=self.step_id, gate_c=gate_c, source=source,
                        idle_c=idle, margin_c=s["margin_c"], method=_gate.METHOD_ID)
    self.log("gate_decided %.1f C (%s, idle %s, margin %s)" % (gate_c, source, idle, s["margin_c"]))
    return _gate.wait_for(api, self.clock, gate_c, s["hold_s"], self._note, s.get("max_gate_wait_s"))


CampaignRunner._hg_api = _hg_api
CampaignRunner._note = _note
CampaignRunner._gate_settings = _gate_settings
CampaignRunner._run_calibrate = _run_calibrate


def _apply_idle_power(self):
    """Give heatguard the measured loaded-idle GPU power, so it can verify idle after a heat stop."""
    w = getattr(self, "calibrated_idle_gpu_w", None)
    if w is not None and self.client is not None:
        self.client.idle_power_w = w


def _restore_calibration(self):
    """Reload the last good calibration from this run's journal when its calibrate_gate step is already done."""
    if getattr(self, "calibrated_idle_c", None) is not None:
        return
    from core.campaign import boot_check as _bc   # 46.31: never reuse a calibration from before the last boot
    _boot = _bc.boot_time_s()
    last = None
    for rec in self.journal.read_all():
        if rec.get("kind") == "gate_calibrated" and rec.get("ok") and not _bc.before_boot(rec, _boot):   # 46.31
            last = rec
    if last is None:
        return
    self.calibrated_idle_c = last["idle_c"]
    self.calibrated_idle_gpu_w = last.get("idle_gpu_w")
    _apply_idle_power(self)
    self.journal.append("gate_restored", idle_c=last["idle_c"], idle_gpu_w=last.get("idle_gpu_w"),
                        from_seq=last.get("seq"))
    self.log("gate restored from journal: idle %.1f C, idle GPU power %s" % (last["idle_c"], last.get("idle_gpu_w")))


CampaignRunner._restore_calibration = _restore_calibration


def _redo_after_boot(self):
    """46.31: after a reboot a continued run verifies its server and measures its idle again."""
    from core.campaign import boot_check as _bc
    boot = _bc.boot_time_s()
    for sid in _bc.steps_to_redo(self.journal.read_all(), self.cfg["steps"], self.done_steps, boot):
        self.done_steps.discard(sid)
        self.journal.append("step_redo_after_boot", step_id=sid, boot_s=boot)
        self.log("step %s finished before the last boot; run again" % sid)


CampaignRunner._redo_after_boot = _redo_after_boot
CampaignRunner._gate_wait = _gate_wait
