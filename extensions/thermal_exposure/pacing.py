"""
extensions/thermal_exposure/pacing.py: session plans for thermal sessions.

Registered in alems.harness.pacing. Each plan only decides the next step;
run_experiment executes it (safety guard, retries, persistence, recording).

  back_to_back        goals one after another, no planned pause
  fixed_pause         planned pause = gap_factor x tau_s after each goal
  matched_throughput  planned pause = 3600 * p / S - t (one workflow per session),
                      refused before the session when below zero
  linear_first        per goal: linear; the agent only if linear failed, right after
  calibration_steps   hold a load task for hold_s, then rest for rest_s; repeat
  warm_start_pairs    every (task, workflow) once cool (start gate) and once warm
                      (heat to target_c, then the goal at once), interleaved by seed

Goal order: blocks of every (task, workflow) pair, one block per repeat,
shuffled with seed + repeat, so a stored seed reproduces the order.
No planned pause follows the last goal (the recording's cooling tail covers it).
tau_s always carries tau_status and tau_source; a provisional value is never
presented as measured.

With a continuous recording open, every plan records which profile ran (id,
SHA-256, plan name, parameters) and labels the recording's time line:
goal_slot per goal (linear_first: one slot for the linear goal and the agent
goal that followed it), pause per planned wait, calibration_step per load hold.
Labels never move run boundaries; run_slot and gap spans stay the recorder's.
"""

import hashlib
import json
import logging
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from alems_sdk.session_plan import SessionPlanABC, done, goal, heat, load_step, wait

logger = logging.getLogger(__name__)

TAU_STATUS = ("PROVISIONAL", "PILOT_ONLY", "MEASURED")
_GOALS = {
    "goals": {"type": "list", "required": True},
    "repeats": {"type": "number", "required": True},
    "seed": {"type": "number", "required": True},
}


def _list_errors(cls, params, keys):
    # type: (Any, Dict[str, Any], Tuple[str, ...]) -> List[str]
    """List parameters must be non-empty lists of strings (the SDK checks numbers and choices)."""
    out = []
    for k in keys:
        v = params.get(k)
        if v is not None and (not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v)):
            out.append("%s: %s must be a non-empty list of names" % (cls.NAME, k))
    return out


def goal_order(goals, workflows, repeats, seed):
    # type: (List[str], List[str], int, int) -> List[Tuple[str, str]]
    """Every (task, workflow) pair once per repeat; each block shuffled with seed + repeat."""
    order = []
    for r in range(int(repeats)):
        block = [(t, w) for t in goals for w in workflows]
        random.Random(int(seed) + r).shuffle(block)
        order.extend(block)
    return order


def profile_identity(config_path):
    # type: (Optional[str]) -> Tuple[str, Optional[str]]
    """Profile id (file name without extension) and SHA-256 of the file bytes; unknown without a file."""
    if not config_path:
        return "unknown", None
    path = Path(config_path)
    try:
        return path.stem, hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        logger.warning("session plan: profile %s unreadable for its hash: %s", config_path, exc)
        return path.stem, None


class _Labels(object):
    """Writes a plan's identity and spans into the open recording; does nothing without one."""

    def __init__(self, recorder):
        # type: (Any) -> None
        """recorder: the open recording (needs add_plan_span, record_plan, session_ns) or None."""
        self.rec = recorder if hasattr(recorder, "add_plan_span") else None
        self.seen = 0

    def identity(self, name, params, config_path):
        # type: (str, Dict[str, Any], Optional[str]) -> None
        """te_session: profile id and hash, plan name and parameters (tau with its status included)."""
        if self.rec is not None:
            pid, sha = profile_identity(config_path)
            self.rec.record_plan(pid, sha, name, params)

    def new(self, history):
        # type: (List[Any]) -> List[Any]
        """Outcomes not labelled yet."""
        items, self.seen = history[self.seen:], len(history)
        return items

    def span(self, kind, name, start_wall, end_wall, attrs):
        # type: (str, str, Optional[int], Optional[int], Dict[str, Any]) -> None
        """One span on the recording's time line (wall ns converted); skipped when a time is missing."""
        if self.rec is None or start_wall is None or end_wall is None:
            return
        self.rec.add_plan_span(kind, name, self.rec.session_ns(start_wall), self.rec.session_ns(end_wall), attrs)

    def standard(self, outcome, rule):
        # type: (Any, str) -> None
        """goal_slot for a goal, pause for a wait (calibration plans label their own load steps)."""
        s = outcome.step
        if s.kind == "wait":
            self.span("pause", "pause:%s" % rule, outcome.step_start_utc_ns, outcome.end_utc_ns,
                      {"planned_s": outcome.planned_s, "actual_s": outcome.actual_s, "rule": rule})
        elif s.kind == "goal":
            self.span("goal_slot", "goal_slot:%s" % s.meta.get("slot"), outcome.first_run_start_ns,
                      outcome.last_run_end_ns, _slot_attrs([outcome], s.workflow, None))


def _slot_attrs(outcomes, workflow, agent_attempt):
    # type: (List[Any], str, Optional[str]) -> Dict[str, Any]
    """goal_slot attributes: goal ids (comma separated), workflow, run ids in attempt order, final success."""
    attrs = {"goal_id": ",".join(str(g) for o in outcomes for g in o.goal_ids) or "none",
             "workflow": workflow, "attempt_run_ids": [r for o in outcomes for r in o.run_ids],
             "success": bool(outcomes[-1].success)}
    if agent_attempt is not None:
        attrs["agent_attempt"] = agent_attempt
    return attrs


class _OrderedGoals(SessionPlanABC):
    """Shared base: a fixed goal order with an optional planned pause between goals."""

    PARAMS = dict(_GOALS, workflows={"type": "list", "required": True})
    LIST_KEYS = ("goals", "workflows")

    @classmethod
    def validate(cls, params):
        # type: (Dict[str, Any]) -> List[str]
        """SDK checks plus list checks; repeats must be a whole number of at least 1."""
        errors = super().validate(params) + _list_errors(cls, params, cls.LIST_KEYS)
        r = params.get("repeats")
        if isinstance(r, (int, float)) and not isinstance(r, bool) and (r < 1 or int(r) != r):
            errors.append("%s: repeats must be a whole number >= 1" % cls.NAME)
        return errors

    def start(self, params, context):
        # type: (Dict[str, Any], Dict[str, Any]) -> None
        """Build the goal order once; every planned task must be one the session can run."""
        missing = [t for t in params["goals"] if t not in context["tasks"]]
        if missing:
            raise ValueError("goals %s are not in the experiment's tasks" % missing)
        order = goal_order(params["goals"], self._workflows(params), params["repeats"], params["seed"])
        # Resume after a stop: goals finished in the interrupted attempt are dropped (first n occurrences
        # of each task and workflow); the rest keep their original slot numbers.
        done = dict(context.get("resume_done") or {})
        self.order, self.slot_numbers = [], []
        for i, tw in enumerate(order):
            if done.get(tw, 0) > 0:
                done[tw] -= 1
                continue
            self.order.append(tw)
            self.slot_numbers.append(i + 1)
        self.pause_s = self._pause(params)
        self.labels = _Labels(context.get("recorder"))
        self.labels.identity(self.NAME, params, context.get("config_path"))

    def _workflows(self, params):
        # type: (Dict[str, Any]) -> List[str]
        """Workflows run for every goal."""
        return list(params["workflows"])

    def _pause(self, params):
        # type: (Dict[str, Any]) -> Optional[float]
        """Planned pause between goals; None means no pause step."""
        return None

    def next_step(self, history):
        # type: (List[Any]) -> Any
        """Goal, then its pause (if any), until the order is used up; no pause after the last goal."""
        for o in self.labels.new(history):
            self.labels.standard(o, self.NAME)
        goals_done = sum(1 for o in history if o.step.kind == "goal")
        last_was_goal = bool(history) and history[-1].step.kind == "goal"
        if self.pause_s is not None and last_was_goal and goals_done < len(self.order):
            return wait(self.pause_s, self.NAME, meta={"rule": self.NAME})
        if goals_done >= len(self.order):
            return done()
        task, workflow = self.order[goals_done]
        return goal(task, workflow, meta={"slot": self.slot_numbers[goals_done]})


class BackToBack(_OrderedGoals):
    """Goals one after another; only the safety guard's own rest separates them."""

    NAME = "back_to_back"


class FixedPause(_OrderedGoals):
    """Planned pause = gap_factor x tau_s; one gap factor per session."""

    NAME = "fixed_pause"
    PARAMS = dict(_OrderedGoals.PARAMS,
                  gap_factor={"type": "number", "required": True},
                  tau_s={"type": "number", "required": True},
                  tau_status={"choices": list(TAU_STATUS), "required": True},
                  tau_source={"type": "text", "required": True})

    @classmethod
    def validate(cls, params):
        # type: (Dict[str, Any]) -> List[str]
        """gap_factor >= 0 and tau_s > 0; a negative pause is never clamped."""
        errors = super().validate(params)
        if isinstance(params.get("gap_factor"), (int, float)) and params["gap_factor"] < 0:
            errors.append("fixed_pause: gap_factor must be >= 0")
        if isinstance(params.get("tau_s"), (int, float)) and params["tau_s"] <= 0:
            errors.append("fixed_pause: tau_s must be > 0")
        return errors

    def _pause(self, params):
        # type: (Dict[str, Any]) -> Optional[float]
        """gap_factor x tau_s; tau_status says whether tau is measured or a scheduling value."""
        return float(params["gap_factor"]) * float(params["tau_s"])


class MatchedThroughput(_OrderedGoals):
    """
    Planned pause G = 3600 * p / S - t for one workflow: p = success probability per submitted
    goal, t = mean wall seconds per submitted goal (retries included), S = target successful
    goals per hour. p and t come from a pilot stored in the profile (never reused in the session).
    """

    NAME = "matched_throughput"
    PARAMS = dict(_GOALS,
                  workflow={"choices": ["linear", "agentic"], "required": True},
                  target_successes_per_hour={"type": "number", "required": True},
                  pilot_success_probability={"type": "number", "required": True},
                  pilot_mean_goal_s={"type": "number", "required": True},
                  pilot_goal_ids={"type": "list", "required": True})
    LIST_KEYS = ("goals",)

    @classmethod
    def validate(cls, params):
        # type: (Dict[str, Any]) -> List[str]
        """p in (0, 1], t and S above 0, pilot goal ids listed."""
        errors = super().validate(params)
        p, t, s = (params.get(k) for k in ("pilot_success_probability", "pilot_mean_goal_s",
                                            "target_successes_per_hour"))
        if isinstance(p, (int, float)) and not 0 < p <= 1:
            errors.append("matched_throughput: pilot_success_probability must be in (0, 1]")
        if any(isinstance(v, (int, float)) and v <= 0 for v in (t, s)):
            errors.append("matched_throughput: pilot_mean_goal_s and target_successes_per_hour must be > 0")
        if not isinstance(params.get("pilot_goal_ids"), list) or not params.get("pilot_goal_ids"):
            errors.append("matched_throughput: pilot_goal_ids must list the pilot goals")
        return errors

    def _workflows(self, params):
        # type: (Dict[str, Any]) -> List[str]
        """One workflow per session: the pause is computed for that workflow's pilot values."""
        return [params["workflow"]]

    def _pause(self, params):
        # type: (Dict[str, Any]) -> Optional[float]
        """Computed once; below zero the session is refused (the target cannot be reached)."""
        gap = 3600.0 * params["pilot_success_probability"] / params["target_successes_per_hour"] \
            - params["pilot_mean_goal_s"]
        if gap < 0:
            raise ValueError("computed pause %.1f s is below zero: the target throughput cannot be reached" % gap)
        return gap


class LinearFirst(SessionPlanABC):
    """Per goal slot: linear; the agent only when linear failed, run straight after in the real sequence."""

    NAME = "linear_first"
    PARAMS = dict(_GOALS)

    @classmethod
    def validate(cls, params):
        # type: (Dict[str, Any]) -> List[str]
        """SDK checks plus the goal list."""
        return super().validate(params) + _list_errors(cls, params, ("goals",))

    def start(self, params, context):
        # type: (Dict[str, Any], Dict[str, Any]) -> None
        """Slot order: tasks shuffled per repeat with seed + repeat."""
        missing = [t for t in params["goals"] if t not in context["tasks"]]
        if missing:
            raise ValueError("goals %s are not in the experiment's tasks" % missing)
        self.slots = [t for t, _ in goal_order(params["goals"], ["linear"], params["repeats"], params["seed"])]
        self.labels = _Labels(context.get("recorder"))
        self.labels.identity(self.NAME, params, context.get("config_path"))

    def next_step(self, history):
        # type: (List[Any]) -> Any
        """The agent follows a failed linear goal of the same slot; otherwise the next slot starts."""
        self._label_slots(history)
        if history and history[-1].step.workflow == "linear" and history[-1].success is not True:
            slot = history[-1].step.meta["slot"]
            return goal(history[-1].step.task_id, "agentic", meta={"slot": slot, "agent_attempt": "run"})
        slots_done = sum(1 for o in history if o.step.workflow == "linear")
        if slots_done >= len(self.slots):
            return done()
        return goal(self.slots[slots_done], "linear", meta={"slot": slots_done + 1})


    def _label_slots(self, history):
        # type: (List[Any]) -> None
        """One goal_slot per slot: linear alone (agent not run) or linear plus the agent that followed it."""
        for i in range(self.labels.seen, len(history)):
            pair = _slot_of(history, i)
            if pair:
                self._slot(*pair)
        self.labels.seen = len(history)

    def _slot(self, outcomes, agent_attempt):
        # type: (List[Any], str) -> None
        """The slot spans from the first run of its linear goal to the last run of its final goal."""
        self.labels.span("goal_slot", "goal_slot:%s" % outcomes[0].step.meta.get("slot"),
                         outcomes[0].first_run_start_ns, outcomes[-1].last_run_end_ns,
                         _slot_attrs(outcomes, "linear_first", agent_attempt))


def _slot_of(history, i):
    # type: (List[Any], int) -> Optional[Tuple[List[Any], str]]
    """The slot that outcome i closes: a solved linear goal alone, or the agent with the linear goal before it."""
    o = history[i]
    if o.step.workflow == "linear" and o.success is True:
        return [o], "not_run"
    if o.step.workflow == "agentic":
        return [history[i - 1], o], "run"
    return None


class CalibrationSteps(SessionPlanABC):
    """Hold load_task for hold_s, rest for rest_s; repeat. A step should be one long task (steady load)."""

    NAME = "calibration_steps"
    PARAMS = {
        "load_task": {"type": "text", "required": True},
        "workflow": {"choices": ["linear", "agentic"], "required": True},
        "channel": {"type": "text", "required": True},      # power channel the load is meant to excite
        "level": {"type": "number", "required": True},      # nominal load level, as named in the profile
        "hold_s": {"type": "number", "required": True},
        "rest_s": {"type": "number", "required": True},
        "repeats": {"type": "number", "required": True},
    }

    @classmethod
    def validate(cls, params):
        # type: (Dict[str, Any]) -> List[str]
        """hold_s and repeats above 0, rest_s at least 0."""
        errors = super().validate(params)
        if any(isinstance(params.get(k), (int, float)) and params[k] <= 0 for k in ("hold_s", "repeats")):
            errors.append("calibration_steps: hold_s and repeats must be > 0")
        if isinstance(params.get("rest_s"), (int, float)) and params["rest_s"] < 0:
            errors.append("calibration_steps: rest_s must be >= 0")
        return errors

    def start(self, params, context):
        # type: (Dict[str, Any], Dict[str, Any]) -> None
        """The load task must be one the session can run."""
        if params["load_task"] not in context["tasks"]:
            raise ValueError("load_task %r is not in the experiment's tasks" % params["load_task"])
        self.p = params
        self.labels = _Labels(context.get("recorder"))
        self.labels.identity(self.NAME, params, context.get("config_path"))

    def next_step(self, history):
        # type: (List[Any]) -> Any
        """load_step, rest, load_step, ... ; no rest after the last step."""
        for o in self.labels.new(history):
            self._label(o)
        steps = sum(1 for o in history if o.step.kind == "load_step")
        if history and history[-1].step.kind == "load_step" and steps < int(self.p["repeats"]):
            return wait(self.p["rest_s"], "calibration rest", meta={"rule": self.NAME})
        if steps >= int(self.p["repeats"]):
            return done()
        return load_step(self.p["load_task"], self.p["workflow"], self.p["hold_s"], meta={"step": steps + 1})

    def _label(self, o):
        # type: (Any) -> None
        """calibration_step per hold (settling is decided by the calibration analysis, not here); pause per rest."""
        if o.step.kind == "wait":
            self.labels.standard(o, self.NAME)
            return
        self.labels.span("calibration_step", "calibration_step:%s" % o.step.meta.get("step"), o.first_run_start_ns,
                         o.last_run_end_ns, {"channel": self.p["channel"], "level": float(self.p["level"]),
                                             "hold_s": float(self.p["hold_s"]), "hold_achieved": bool(o.hold_achieved)})


class WarmStartPairs(SessionPlanABC):
    """
    Every (task, workflow) runs once per arm per repeat (spec 46.15); arms cool and warm by default.

    Cool: the goal under the normal start gate. Warm: a heat step (forced decode chunks on the
    same model until the guard's hottest temperature reaches target_c), then the goal at once,
    with no goal in between. Pair order and the arm order inside each pair are shuffled with the
    seed, so warm and cool goals interleave and the order is reproducible.
    """

    NAME = "warm_start_pairs"
    PARAMS = dict(_GOALS, workflows={"type": "list", "required": True},
                  target_c={"type": "number", "required": True},
                  max_s={"type": "number", "required": True},
                  chunk_tokens={"type": "number", "required": True},
                  heat_prompt={"type": "text", "required": True},
                  arms={"type": "list", "required": False})   # [cool, warm] (default), [warm] or [cool]
    LIST_KEYS = ("goals", "workflows", "arms")
    ARMS = ("cool", "warm")

    @classmethod
    def validate(cls, params):
        # type: (Dict[str, Any]) -> List[str]
        """SDK checks, list checks, and positive heat limits."""
        errors = super().validate(params) + _list_errors(cls, params, cls.LIST_KEYS)
        if any(isinstance(params.get(k), (int, float)) and params[k] <= 0 for k in ("max_s", "chunk_tokens", "repeats")):
            errors.append("warm_start_pairs: max_s, chunk_tokens and repeats must be > 0")
        if not params.get("heat_prompt"):
            errors.append("warm_start_pairs: heat_prompt must not be empty")
        arms = params.get("arms")
        if isinstance(arms, list) and (not set(arms) <= set(cls.ARMS) or len(set(arms)) != len(arms)):
            errors.append("warm_start_pairs: arms must be distinct values from %s" % list(cls.ARMS))
        return errors

    def start(self, params, context):
        # type: (Dict[str, Any], Dict[str, Any]) -> None
        """Build the interleaved order once; every task must be one the session can run."""
        missing = [t for t in params["goals"] if t not in context["tasks"]]
        if missing:
            raise ValueError("goals %s are not in the experiment's tasks" % missing)
        self.p = params
        self.seq = self.order(params)
        # Resume after a stop: drop the first n finished occurrences of each (task, workflow), as _OrderedGoals does.
        left = dict(context.get("resume_done") or {})
        kept = []
        for item in self.seq:
            if left.get(item[:2], 0) > 0:
                left[item[:2]] -= 1
                continue
            kept.append(item)
        self.seq = kept
        self.labels = _Labels(context.get("recorder"))
        self.labels.identity(self.NAME, params, context.get("config_path"))

    @staticmethod
    def order(params):
        # type: (Dict[str, Any]) -> List[Tuple[str, str, str, int]]
        """(task, workflow, arm, slot) list: pairs in goal_order, arms shuffled per pair with the seed."""
        rng = random.Random(int(params["seed"]) * 7919 + 1)   # its own stream: pair order stays goal_order's
        chosen = list(params.get("arms") or WarmStartPairs.ARMS)
        out = []
        for task, wf in goal_order(params["goals"], params["workflows"], params["repeats"], params["seed"]):
            arms = list(chosen)
            rng.shuffle(arms)                # one arm: nothing to shuffle; two: interleaved by seed
            for arm in arms:
                out.append((task, wf, arm, len(out) + 1))
        return out

    def next_step(self, history):
        # type: (List[Any]) -> Any
        """Warm goals get a heat step right before them; cool goals start under the gate."""
        for o in self.labels.new(history):
            self._label(o)
        goals_done = sum(1 for o in history if o.step.kind == "goal")
        if goals_done >= len(self.seq):
            return done()
        task, wf, arm, slot = self.seq[goals_done]
        if arm == "warm" and not (history and history[-1].step.kind == "heat"):
            return heat(self.p["target_c"], self.p["max_s"], int(self.p["chunk_tokens"]), self.p["heat_prompt"],
                        meta={"slot": slot})
        return goal(task, wf, meta={"slot": slot, "arm": arm})

    def _label(self, o):
        # type: (Any) -> None
        """heat_up span per heat step (outside every goal window); goal_slot per goal with its arm."""
        if o.step.kind == "heat":
            self.labels.span("heat_up", "heat_up:%s" % o.step.meta.get("slot"), o.step_start_utc_ns, o.end_utc_ns,
                             {"target_c": o.step.target_c, "start_c": o.start_c, "end_c": o.end_c,
                              "reached": bool(o.hold_achieved), "max_s": o.planned_s, "actual_s": o.actual_s,
                              "reason": o.failure_reason})
            return
        attrs = _slot_attrs([o], o.step.workflow, None)
        attrs["arm"] = o.step.meta.get("arm")
        self.labels.span("goal_slot", "goal_slot:%s" % o.step.meta.get("slot"), o.first_run_start_ns,
                         o.last_run_end_ns, attrs)
