"""
core/execution/session_plan.py: plan-driven experiment session.

When an experiment config has a session_plan block, run_experiment runs this
loop instead of its fixed tasks x providers x repetitions loop (which stays
unchanged when no plan is configured). The plan (entry point group
alems.harness.pacing) chooses each step; this module executes it:

  goal       one goal through execute_goal (retries, persistence, safety gate)
  load_step  goals of one task back to back until hold_s has passed
  heat       forced decode chunks on the session's model (not a goal: no goal
             rows) until the guard's hottest temperature reaches target_c or
             hold_s passes; start and end temperatures go into the outcome
  wait       a planned pause (the safety guard may still wait longer before
             the next goal; that wait is visible as first_run_start_ns minus
             step_start_utc_ns of the next goal, never counted as pacing)
  done       end the session

One experiment row per (task, provider) is created on first use and reused, so
experiment identity and provider/task relations stay as in the fixed loop.
Outcomes are read from the goal tables after each goal; the plan always sees
what really happened, failures included. The plan's own state lives in
memory: a crash ends the session (no silent resume, so no step is skipped or
repeated without a record).
"""

import logging
import time
from typing import Any, Callable, Dict, List, Optional

from alems_sdk.session_plan import STEP_KINDS, WORKFLOWS, Outcome, Step

logger = logging.getLogger(__name__)

PLAN_GROUP = "alems.harness.pacing"


class SessionPlanError(ValueError):
    """The session plan or its configuration is invalid; raised before any step runs."""


def load_plan(name):
    # type: (str) -> Any
    """Plan class registered under alems.harness.pacing with this name."""
    from importlib.metadata import entry_points
    eps = entry_points()
    group = eps.select(group=PLAN_GROUP) if hasattr(eps, "select") else eps.get(PLAN_GROUP, [])
    for ep in group:
        if ep.name == name:
            return ep.load()
    raise SessionPlanError("no session plan named %r in %s" % (name, PLAN_GROUP))


def check_step(step, tasks, providers):
    # type: (Step, List[str], List[str]) -> None
    """Refuse a malformed step before it runs (a plan bug must never run the wrong work)."""
    if step.kind not in STEP_KINDS:
        raise SessionPlanError("unknown step kind %r" % step.kind)
    if step.kind in ("goal", "load_step"):
        if step.task_id not in tasks:
            raise SessionPlanError("step task %r is not in the session's tasks %s" % (step.task_id, tasks))
        if step.workflow not in WORKFLOWS:
            raise SessionPlanError("step workflow %r is not one of %s" % (step.workflow, WORKFLOWS))
        if step.provider is not None and step.provider not in providers:
            raise SessionPlanError("step provider %r is not in the session's providers" % step.provider)
    if step.kind == "load_step" and not (step.hold_s and step.hold_s > 0):
        raise SessionPlanError("load_step needs hold_s above 0")
    if step.kind == "wait" and (step.seconds is None or step.seconds < 0):
        raise SessionPlanError("wait needs seconds >= 0 (a negative pause is never clamped)")
    if step.kind == "heat":
        if step.target_c is None or not (step.hold_s and step.hold_s > 0) or not (step.tokens and step.tokens > 0):
            raise SessionPlanError("heat needs target_c, hold_s above 0 and tokens above 0")
        if not step.prompt:
            raise SessionPlanError("heat needs a prompt (from the plan's parameters)")
        if step.provider is not None and step.provider not in providers:
            raise SessionPlanError("step provider %r is not in the session's providers" % step.provider)


def finished_goal_counts(conn, attempt_id):
    # type: (Any, Optional[int]) -> Dict[tuple, int]
    """
    Goals already finished in earlier interrupted attempts of the same sequencer step, per (task, workflow).

    Used when the sequencer resumes a step after a stop: those goals are not run again. A goal counts
    when it has a finish time (solved or failed); a goal cut off mid-run has none and runs again.
    Outside the sequencer (no attempt) the count is empty.
    """
    if attempt_id is None:
        return {}
    rows = conn.execute(
        "SELECT g.task_id, g.workflow_type, COUNT(DISTINCT g.goal_id) "
        "FROM energy_validation_seq_attempts cur "
        "JOIN energy_validation_seq_attempts a ON a.step_id = cur.step_id AND a.attempt_id <> cur.attempt_id "
        " AND a.execution_status = 'interrupted' "
        "JOIN energy_validation_seq_attempt_runs l ON l.attempt_id = a.attempt_id "
        "JOIN goal_attempt ga ON ga.run_id = l.run_id "
        "JOIN goal_execution g ON g.goal_id = ga.goal_id "
        "WHERE cur.attempt_id = ? AND g.finished_at IS NOT NULL "
        "GROUP BY g.task_id, g.workflow_type", (attempt_id,)).fetchall()
    return {(t, w): int(n) for t, w, n in rows}


def run_session_plan(session_plan, tasks, providers, deps, plan_cls=None, recorder=None, config_path=None):
    # type: (Dict[str, Any], List[str], List[str], Dict[str, Callable], Any, Any, Optional[str]) -> List[Outcome]
    """
    Run one plan-driven session and return every outcome.

    Args:
        session_plan: {"plugin": name, "params": {...}} from the experiment config.
        tasks, providers: ids available to the plan (from the experiment config).
        deps: execution functions (production_deps() in real runs, fakes in tests).
        plan_cls: plan class (tests); None loads it from the entry point group.
        recorder: the open continuous recording, passed to the plan for its spans.
        config_path: the experiment config file, so the plan can record which profile ran.
    """
    name = (session_plan or {}).get("plugin")
    params = dict((session_plan or {}).get("params") or {})
    cls = plan_cls or load_plan(name)
    errors = cls.validate(params)
    if errors:
        raise SessionPlanError("; ".join(errors))
    plan = cls()
    try:
        resume_done = deps["finished"]() if "finished" in deps else {}
        if resume_done:
            logger.info("session plan: resumed step, %d goal(s) already finished are not run again",
                        sum(resume_done.values()))
        plan.start(params, {"tasks": list(tasks), "providers": list(providers), "recorder": recorder,
                            "config_path": config_path, "resume_done": resume_done})
    except ValueError as exc:            # e.g. a computed pause below zero: refused before any step
        raise SessionPlanError("plan %s refused the session: %s" % (name or cls.NAME, exc))
    history = []  # type: List[Outcome]
    try:
        _loop(plan, history, tasks, providers, deps)
    finally:
        deps["finish"]()                  # experiment rows closed even after an error
    return history


def _loop(plan, history, tasks, providers, deps):
    # type: (Any, List[Outcome], List[str], List[str], Dict[str, Callable]) -> None
    """Ask the plan, check the step, run it, record the outcome; until done."""
    while True:
        step = plan.next_step(list(history))
        check_step(step, tasks, providers)
        if step.kind == "done":
            logger.info("session plan: done after %d steps", len(history))
            return
        history.append(_run_step(step, providers, deps, len(history) + 1))


def _run_step(step, providers, deps, index):
    # type: (Step, List[str], Dict[str, Callable], int) -> Outcome
    """Dispatch one step to its runner."""
    logger.info("session plan step %d: %s %s %s", index, step.kind, step.task_id or "", step.workflow or step.label or "")
    if step.kind == "wait":
        return _run_wait(step, deps)
    provider = step.provider or providers[0]
    if step.kind == "goal":
        return _run_goal(step, provider, deps)
    if step.kind == "heat":
        return _run_heat(step, provider, deps)
    return _run_load(step, provider, deps)


def _run_wait(step, deps):
    # type: (Step, Dict[str, Callable]) -> Outcome
    """Planned pause; actual length measured on the monotonic clock."""
    t_utc, t0 = deps["utc_ns"](), deps["mono"]()
    deps["wait"](step.seconds, step.label or "planned pause")
    return Outcome(step=step, status="completed", step_start_utc_ns=t_utc, end_utc_ns=deps["utc_ns"](),
                   planned_s=step.seconds, actual_s=deps["mono"]() - t0)


def _run_goal(step, provider, deps):
    # type: (Step, str, Dict[str, Callable]) -> Outcome
    """One goal; an execution error is a failed outcome the plan sees (start refusals propagate)."""
    out = Outcome(step=step, status="completed", step_start_utc_ns=deps["utc_ns"]())
    _execute_into(out, step, provider, deps)
    out.end_utc_ns = deps["utc_ns"]()
    return out


def _run_load(step, provider, deps):
    # type: (Step, str, Dict[str, Callable]) -> Outcome
    """Goals back to back until hold_s has passed; success only if every goal was solved."""
    out = Outcome(step=step, status="completed", step_start_utc_ns=deps["utc_ns"](), planned_s=step.hold_s)
    t0 = deps["mono"]()
    while deps["mono"]() - t0 < step.hold_s:
        _execute_into(out, step, provider, deps)
        if out.status == "error":
            break                         # an execution error ends the hold early (recorded)
    out.actual_s = deps["mono"]() - t0
    out.hold_achieved = out.actual_s >= step.hold_s
    out.end_utc_ns = deps["utc_ns"]()
    return out


def _run_heat(step, provider, deps):
    # type: (Step, str, Dict[str, Callable]) -> Outcome
    """
    Forced decode chunks until the hottest temperature reaches target_c or hold_s passes.

    The temperature is checked before every chunk, so the overshoot is at most one chunk
    (end_c records it). Not reaching the target, or a blind guard, is a failed outcome the
    plan sees; a guard refusal ends the session as for goals.
    """
    out = Outcome(step=step, status="completed", step_start_utc_ns=deps["utc_ns"](), planned_s=step.hold_s)
    t0 = deps["mono"]()
    cur = out.start_c = deps["hottest_c"]()
    while True:
        if cur is None:
            out.status, out.failure_reason = "failed", "blind: no fresh temperature reading"
            break
        if cur >= step.target_c:
            break
        if deps["mono"]() - t0 >= step.hold_s:
            out.status, out.failure_reason = "failed", "target %.1f C not reached in %.0f s" % (step.target_c, step.hold_s)
            break
        try:
            deps["heat_chunk"](provider, step.tokens, step.prompt)
        except deps["refusal"]:
            raise
        except Exception as exc:          # a failed chunk ends the heat up (recorded), the session goes on
            out.status, out.failure_reason = "error", "%s: %s" % (type(exc).__name__, exc)
            break
        cur = deps["hottest_c"]()
    out.end_c = cur
    out.actual_s = deps["mono"]() - t0
    out.hold_achieved = cur is not None and cur >= step.target_c
    out.success = out.hold_achieved
    out.end_utc_ns = deps["utc_ns"]()
    return out


def _guard_hottest_c():
    # type: () -> Optional[float]
    """Hottest temperature from the session's safety guard; None without a guard or when blind."""
    from core.safety.hook import ensure_guard
    g = ensure_guard()
    return g.hottest_temp_c() if g is not None else None


def _execute_into(out, step, provider, deps):
    # type: (Outcome, Step, str, Dict[str, Callable]) -> None
    """Run one goal and merge its result into out (ids appended, success and-ed)."""
    try:
        goal_id = deps["execute"](step.task_id, provider, step.workflow)
    except deps["refusal"]:
        raise                             # the safety guard refused: the session ends
    except Exception as exc:
        logger.warning("session plan: goal %s/%s raised %s", step.task_id, step.workflow, exc)
        out.status, out.success = "error", False
        out.failure_reason = "%s: %s" % (type(exc).__name__, exc)
        return
    res = deps["result"](goal_id)
    out.goal_ids.append(goal_id)
    out.attempt_ids.extend(res["attempt_ids"])
    out.run_ids.extend(res["run_ids"])
    if out.first_run_start_ns is None:
        out.first_run_start_ns = res["first_run_start_ns"]
    if res.get("last_run_end_ns") is not None:
        out.last_run_end_ns = res["last_run_end_ns"]
    solved = bool(res["success"])
    out.success = solved if out.success is None else (out.success and solved)
    if not solved and out.status == "completed":
        out.status = "failed"
        out.failure_reason = res.get("failure_reason")


def production_deps(harness, runner, config, args, goal_tracker, retry_coordinator):
    # type: (Any, Any, Any, Any, Any, Any) -> Dict[str, Callable]
    """Execution functions backed by the real harness, runner and goal tables."""
    from core.observability import status as obs_status
    from core.safety.thermal_guard import GuardRefused
    if not getattr(args, "save_db", False):
        # outcomes are read from the goal tables, so a plan session always stores its goals
        raise SessionPlanError("a session plan needs save_db (outcomes come from the goal tables)")
    rt = _Runtime(harness, runner, config, args, goal_tracker, retry_coordinator)
    return {"execute": rt.execute, "result": rt.result, "finish": rt.finish, "finished": rt.finished,
            "wait": obs_status.wait, "heat_chunk": rt.heat_chunk, "hottest_c": _guard_hottest_c,
            "utc_ns": time.time_ns, "mono": time.monotonic, "refusal": GuardRefused}


class _Runtime(object):
    """Per (task, provider) executors and experiment rows, created on first use and reused."""

    def __init__(self, harness, runner, config, args, goal_tracker, retry_coordinator):
        # type: (Any, Any, Any, Any, Any, Any) -> None
        """Store the run_experiment objects; nothing is opened until the first goal."""
        self.harness, self.runner, self.config, self.args = harness, runner, config, args
        self.goal_tracker, self.retry_coordinator = goal_tracker, retry_coordinator
        self.db = self.hw_id = self.env_id = self.policy = None
        self.units = {}   # type: Dict[tuple, Dict[str, Any]]
        self.rep = {}     # type: Dict[tuple, int]

    def _open_db(self):
        # type: () -> None
        """Store, hardware row and retry policy, once per session (as the fixed loop does per task)."""
        if self.db is not None:
            return
        self.db, self.hw_id, self.env_id = self.runner.setup_database()
        self.config.sync_task_categories(self.db.db.conn)
        self.policy = _policy(self.retry_coordinator, self.db, self.args)

    def _unit(self, task_id, provider):
        # type: (str, str) -> Dict[str, Any]
        """Executors and experiment row for one (task, provider)."""
        key = (task_id, provider)
        if key not in self.units:
            self._open_db()
            self.units[key] = _make_unit(self, task_id, provider)
        return self.units[key]

    def execute(self, task_id, provider, workflow):
        # type: (str, str, str) -> Optional[int]
        """One goal through execute_goal; rep_num counts goals per (task, provider, workflow)."""
        from core.execution.goal_execution_manager import execute_goal
        from core.retry.retry_adapter import get_retry_adapter
        u = self._unit(task_id, provider)
        rkey = (task_id, provider, workflow)
        self.rep[rkey] = self.rep.get(rkey, 0) + 1
        u["goals"] += 1
        a = self.args
        return execute_goal(
            db=self.db, exp_id=u["exp_id"], hw_id=self.hw_id, harness=self.harness,
            executor=u["executors"][workflow], task=u["task"], workflow_type=workflow,
            rep_num=self.rep[rkey], goal_tracker=self.goal_tracker, policy=self.policy,
            failure_injector=getattr(a, "failure_injector", None), repetitions=1,
            retry_adapter=get_retry_adapter(a),
            recovery_policy_id=getattr(a, "recovery_policy_strategy", "full_restart"),
            cache_collector=getattr(a, "cache_collector", None),
            quality_enabled=getattr(a, "quality_enabled", False))

    def heat_chunk(self, provider, tokens, prompt):
        # type: (str, int, str) -> None
        """
        One forced decode request of exactly `tokens` on the session's model (heat step).

        Same model config as the goals, with its own generation settings; through a
        LinearExecutor directly (not execute_goal), so no goal, attempt or run rows.
        """
        from core.execution.linear import LinearExecutor
        models = self.runner.config.list_models(provider)
        if not models:
            raise SessionPlanError("no models for provider %s" % provider)
        model_id = getattr(self.args, "model", None) or models[0]["model_id"]
        gen = {"n": 1, "min_tokens": int(tokens), "max_tokens": int(tokens), "ignore_eos": True}
        cfg = apply_generation(self.runner.config.get_model_config_v2(provider, model_id), {"generation": gen})
        res = LinearExecutor(cfg).execute(prompt) or {}
        err = res.get("error") or (res.get("execution") or {}).get("error")
        if err:
            raise RuntimeError("heat chunk failed: %s" % err)

    def result(self, goal_id):
        # type: (Optional[int]) -> Dict[str, Any]
        """Success, attempts, runs and first run start of one goal, read from the goal tables."""
        return _goal_result(self.db.db.conn, goal_id)

    def finished(self):
        # type: () -> Dict[tuple, int]
        """Goals finished in earlier interrupted attempts of this sequencer step (empty outside the sequencer)."""
        from core.sequencer.context import current_attempt
        aid = current_attempt()
        if aid is None:
            return {}
        self._open_db()
        return finished_goal_counts(self.db.db.conn, aid)

    def finish(self):
        # type: () -> None
        """Mark each experiment row of the session completed, then close the store (releases the writer lock)."""
        try:
            for u in self.units.values():
                self.runner.update_status(self.db, u["exp_id"], "completed", u["goals"])
        finally:
            if self.db is not None:
                self.db.close()
                self.db = None


GENERATION_KEYS = ("n", "min_tokens", "max_tokens", "ignore_eos", "request_timeout_s")


def apply_generation(cfg, session_plan):
    # type: (Dict[str, Any], Optional[Dict[str, Any]]) -> Dict[str, Any]
    """
    Model config with the profile's generation settings, or cfg itself when there are none.

    Only calibration profiles carry session_plan.generation; every other session gets the
    model config unchanged, so its requests are exactly as before.

    Args:
        cfg: flat model config from get_model_config_v2.
        session_plan: the profile's session_plan block (may be None).

    Returns:
        cfg unchanged, or a copy with 'generation' set and max_tokens taken from it.
    """
    gen = dict((session_plan or {}).get("generation") or {})
    if not gen:
        return cfg
    out = dict(cfg)                   # a copy: the shared model config is never changed
    out["generation"] = gen
    if gen.get("max_tokens") is not None:
        out["max_tokens"] = int(gen["max_tokens"])   # executor and adapter read max_tokens here
    return out


def check_framework(task):
    # type: (Dict[str, Any]) -> Optional[str]
    """
    Plugin agent framework named by a task (for example bfcl_react), registered before the goal runs.

    The harness never fills the framework registry; the scheduled runner registers frameworks itself,
    and a session plan must too, or the attempt crashes before its run starts. Builtin tasks change
    nothing. A framework still unknown after registration stops the session here, before any GPU work.
    Returns the framework name, or None for builtin.
    """
    name = (task or {}).get("framework") or "builtin"
    if name == "builtin":
        return None
    from core.execution.frameworks.bootstrap import framework_registry, register_all_frameworks
    register_all_frameworks()
    known = framework_registry.get_all()
    if name not in known:
        raise ValueError("task %s needs agent framework %r, which no installed plugin provides (known: %s)"
                         % ((task or {}).get("id"), name, sorted(known)))
    return name


def attach_prepare(executors, cfg, provider, session_plan, task_id):
    # type: (Dict[str, Any], Dict[str, Any], str, Optional[Dict[str, Any]], str) -> Optional[str]
    """
    Recovery prepare hook (for example BFCL) on the agentic executor, when session_plan.prepare names one.

    Same plugin group and call as the scheduled runner (alems.harness.prepare), with no fault injected
    (policy B0). Without session_plan.prepare nothing changes. The linear executor gets no hook: it makes
    one model call without tools. Returns the plugin name, or None.
    """
    name = (session_plan or {}).get("prepare")
    if not name:
        return None
    import importlib
    import uuid
    sr = importlib.import_module("core.execution.scheduled_runner")
    make = sr.load_plugin(sr.GROUP_PREPARE, name)
    ex = executors["agentic"]
    ex._raf_context = {"goal_key": "%s_%s" % (task_id, uuid.uuid4().hex[:8]),
                       "temperature": float(cfg.get("temperature") or 0.0), "seed": 0}
    ex._raf_plan = {"task": task_id, "policy": "B0"}
    ex.pre_attempt_hook = make(ex, cfg.get("base_url") or cfg.get("api_endpoint") or "", "B0",
                               reset_path=sr._cache_reset_path(provider), decide=None, metrics=sr.vllm_metrics.read)
    return name


def _make_unit(rt, task_id, provider):
    # type: (_Runtime, str, str) -> Dict[str, Any]
    """Preflight, executors and experiment row for one (task, provider), as the fixed loop builds them."""
    from core.execution.agentic import AgenticExecutor
    from core.execution.linear import LinearExecutor
    from core.utils.preflight import preflight
    from core.utils.task_loader import load_tasks
    task = next(t for t in load_tasks() if t["id"] == task_id)
    models = rt.runner.config.list_models(provider)
    if not models:
        raise SessionPlanError("no models for provider %s" % provider)
    model_id = getattr(rt.args, "model", None) or models[0]["model_id"]
    cfg = apply_generation(rt.runner.config.get_model_config_v2(provider, model_id),
                           getattr(rt.args, "session_plan", None))
    preflight(type("obj", (object,), {"config": cfg})(), provider)
    exp_id = rt.runner.create_experiment(
        rt.db, task["id"], task["name"], provider, cfg, rt.args.country, 1, rt.hw_id, rt.env_id,
        optimizer=False, experiment_type=getattr(rt.args, "experiment_type", "normal"),
        experiment_goal=getattr(rt.args, "experiment_goal", None),
        declared_dedicated_machine=getattr(rt.args, "declared_dedicated_machine", None),
        workflow_mode="comparison")
    task_dict = dict(task, id=task.get("id"), name=task.get("name"), prompt=task["prompt"],
                     meta=task.get("meta", {}), tool_graph=task.get("tool_graph"))
    framework = check_framework(task_dict)
    executors = {"linear": LinearExecutor(cfg), "agentic": AgenticExecutor(cfg)}
    # A prepare hook belongs to a plugin agent framework (for example BFCL tool state); builtin goals in
    # the same session get none.
    attach_prepare(executors, cfg, provider,
                   getattr(rt.args, "session_plan", None) if framework else None, task_id)
    return {"exp_id": exp_id, "task": task_dict, "goals": 0, "executors": executors}


def _policy(retry_coordinator, db, args):
    # type: (Any, Any, Any) -> Any
    """Retry policy with the experiment config's overrides, the same rule as the fixed loop's retry path."""
    from dataclasses import replace
    policy = retry_coordinator.load_policy(db.db.conn, getattr(args, "policy_name", "default"))
    keys = ("retry_on_timeout", "retry_on_tool_error", "retry_on_api_error", "retry_on_wrong_answer",
            "max_retries", "backoff_seconds")
    overrides = {k: getattr(args, k) for k in keys if hasattr(args, k)}
    return replace(policy, **overrides) if overrides else policy


def _goal_result(conn, goal_id):
    # type: (Any, Optional[int]) -> Dict[str, Any]
    """Read-only lookup; an unknown goal (execute_goal returned None) is a failure with no ids."""
    if goal_id is None:
        return {"success": False, "attempt_ids": [], "run_ids": [], "first_run_start_ns": None,
                "last_run_end_ns": None, "failure_reason": "execute_goal returned no goal"}
    row = conn.execute("SELECT success, status FROM goal_execution WHERE goal_id = ?", (goal_id,)).fetchone()
    att = conn.execute("SELECT a.attempt_id, a.run_id, r.start_time_ns, r.end_time_ns FROM goal_attempt a "
                       "LEFT JOIN runs r ON r.run_id = a.run_id WHERE a.goal_id = ? ORDER BY a.attempt_id",
                       (goal_id,)).fetchall()
    starts = [s for _, _, s, _ in att if s is not None]
    ends = [e for _, _, _, e in att if e is not None]
    return {"success": bool(row and row[0]), "attempt_ids": [a for a, _, _, _ in att],
            "run_ids": [r for _, r, _, _ in att if r is not None],
            "first_run_start_ns": min(starts) if starts else None,
            "last_run_end_ns": max(ends) if ends else None,
            "failure_reason": None if (row and row[0]) else "goal status %s" % (row[1] if row else "missing")}
