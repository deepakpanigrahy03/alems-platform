"""
core/cli/cmd_thermal.py: `alems thermal run --profile <file> [--dry-run]`.

A thermal profile is an experiment config with a session_plan block (and
usually a recording block). The command checks the plan before anything
starts; --dry-run prints the planned steps (assuming every goal succeeds)
and runs nothing; otherwise run_experiment runs the profile in this process,
so the store resolver, safety guard and recording behave as for `alems run`.
"""

import argparse
import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def _args(argv):
    # type: (List[str]) -> argparse.Namespace
    """Command line: action run, --profile, --dry-run, --max-steps."""
    p = argparse.ArgumentParser(prog="alems thermal")
    p.add_argument("action", choices=["run"])
    p.add_argument("--profile", required=True, help="experiment config with a session_plan block")
    p.add_argument("--dry-run", action="store_true", help="check the plan and print its steps; run nothing")
    p.add_argument("--max-steps", type=int, default=500, help="dry run: stop listing after this many steps")
    return p.parse_args(argv)


def _load(path):
    # type: (str) -> Dict[str, Any]
    """Profile YAML; refuses one without a session_plan block."""
    import yaml
    with open(path, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh) or {}
    if not doc.get("session_plan"):
        raise ValueError("%s has no session_plan block" % path)
    errors = check_generation(doc)
    if errors:
        raise ValueError("%s: %s" % (path, "; ".join(errors)))
    return doc


def check_generation(doc):
    # type: (Dict[str, Any]) -> List[str]
    """
    Problems with session_plan.generation; an empty list when it is absent or valid.

    The block sends vLLM-only request settings, so it needs a vLLM provider. In a
    calibration_steps profile it must give an exact length (min_tokens = max_tokens,
    ignore_eos true) and a request time limit longer than the hold.
    """
    from core.execution.session_plan import GENERATION_KEYS
    plan = doc.get("session_plan") or {}
    gen = plan.get("generation")
    if gen is None:
        return []
    if not isinstance(gen, dict) or not gen:
        return ["session_plan.generation must be a non-empty mapping"]
    errors = ["session_plan.generation: unknown key %s" % k for k in sorted(gen) if k not in GENERATION_KEYS]
    errors += _generation_values(gen)
    providers = [str(p.get("name", "")) for p in doc.get("providers") or []]
    if not providers or any(not p.startswith("vllm") for p in providers):
        errors.append("session_plan.generation needs vLLM providers only (got %s)" % (", ".join(providers) or "none"))
    if plan.get("plugin") == "calibration_steps":
        errors += _calibration_generation(gen, plan.get("params") or {})
    return errors


def _generation_values(gen):
    # type: (Dict[str, Any]) -> List[str]
    """Types and ranges: counts are whole numbers of at least 1, ignore_eos is true or false."""
    errors = []
    for key in ("n", "min_tokens", "max_tokens"):
        v = gen.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 1):
            errors.append("session_plan.generation.%s must be a whole number of at least 1" % key)
    if gen.get("ignore_eos") is not None and not isinstance(gen["ignore_eos"], bool):
        errors.append("session_plan.generation.ignore_eos must be true or false")
    t = gen.get("request_timeout_s")
    if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float)) or t <= 0):
        errors.append("session_plan.generation.request_timeout_s must be above 0")
    return errors


def _calibration_generation(gen, params):
    # type: (Dict[str, Any], Dict[str, Any]) -> List[str]
    """A calibration hold is one request of exact length that outlasts the hold."""
    errors = []
    if gen.get("min_tokens") is None or gen.get("min_tokens") != gen.get("max_tokens"):
        errors.append("calibration_steps: generation needs min_tokens equal to max_tokens (exact length)")
    if gen.get("ignore_eos") is not True:
        errors.append("calibration_steps: generation needs ignore_eos true (no early stop)")
    hold, t = params.get("hold_s"), gen.get("request_timeout_s")
    if isinstance(hold, (int, float)) and not (isinstance(t, (int, float)) and t > hold):
        errors.append("calibration_steps: generation.request_timeout_s must be longer than hold_s (%s s)" % hold)
    return errors


def dry_run(doc, max_steps):
    # type: (Dict[str, Any], int) -> List[Any]
    """Planned steps, every goal assumed solved; raises SessionPlanError like a real start."""
    from alems_sdk.session_plan import Outcome
    from core.execution.session_plan import SessionPlanError, check_step, load_plan
    plan_cfg = doc["session_plan"]
    tasks = [t["id"] for t in doc.get("tasks") or []]
    providers = [p["name"] for p in doc.get("providers") or []]
    cls = load_plan(plan_cfg.get("plugin"))
    errors = cls.validate(dict(plan_cfg.get("params") or {}))
    if errors:
        raise SessionPlanError("; ".join(errors))
    plan = cls()
    try:
        plan.start(dict(plan_cfg.get("params") or {}), {"tasks": tasks, "providers": providers, "recorder": None})
    except ValueError as exc:
        raise SessionPlanError("plan refused the session: %s" % exc)
    history = []  # type: List[Any]
    while len(history) < max_steps:
        step = plan.next_step(list(history))
        check_step(step, tasks, providers)
        if step.kind == "done":
            break
        history.append(Outcome(step=step, status="completed", success=True, planned_s=step.seconds or step.hold_s))
    return history


def _print_steps(history):
    # type: (List[Any]) -> None
    """One line per planned step."""
    for i, o in enumerate(history, 1):
        s = o.step
        if s.kind == "heat":   # heat step (spec 46.15): no task and no seconds
            what = "to %.0f C, max %.0f s, %d tokens per chunk" % (s.target_c, s.hold_s, s.tokens)
        else:
            what = "%s %s" % (s.task_id, s.workflow) if s.task_id else "%.1f s %s" % (s.seconds, s.label)
        if s.kind == "load_step":
            what += " hold %.1f s" % s.hold_s
        print("%4d  %-9s %s" % (i, s.kind, what))


def _run_profile(path):
    # type: (str) -> int
    """Run the profile through run_experiment in this process (same pattern as `alems run`)."""
    script = Path(__file__).resolve().parents[2] / "core" / "execution" / "tests" / "run_experiment.py"
    spec = importlib.util.spec_from_file_location("_alems_run_experiment", str(script))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    saved = sys.argv
    sys.argv = ["alems-thermal", "--config", str(path)]
    try:
        result = mod.main()
        return result if isinstance(result, int) else 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = saved


def _caller_path(path):
    # type: (str) -> str
    """A relative profile path is relative to the folder alems was run from (the launcher changes folder)."""
    import os
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path(os.environ.get("ALEMS_CALLER_CWD") or os.getcwd()) / p
    return str(p)


def handle_thermal(argv):
    # type: (List[str]) -> int
    """CLI entry; returns a process exit code (2 = invalid profile or plan)."""
    if argv and argv[0] == "analyze":
        # offline analysis (calibrate, exposure, historical): reads a snapshot of a recording store, writes
        # only to the analysis store; same arguments as extensions/thermal_exposure/analysis/cli.py
        from extensions.thermal_exposure.analysis import cli as analysis_cli
        return analysis_cli.main(list(argv[1:]))
    from core.execution.session_plan import SessionPlanError
    a = _args(argv)
    a.profile = _caller_path(a.profile)
    try:
        doc = _load(a.profile)
        steps = dry_run(doc, a.max_steps)
    except (ValueError, OSError) as exc:      # SessionPlanError is a ValueError
        print("alems thermal: %s" % exc, file=sys.stderr)
        return 2
    goals = sum(1 for o in steps if o.step.kind in ("goal", "load_step"))
    print("plan %s: %d steps, %d goal or load steps (all goals assumed solved)"
          % (doc["session_plan"].get("plugin"), len(steps), goals))
    if a.dry_run:
        _print_steps(steps)
        return 0
    return _run_profile(a.profile)


def _step_kind_base():
    # type: () -> Any
    from alems_sdk.sequencer import StepKindABC
    return StepKindABC


class ThermalSessionStep(_step_kind_base()):
    """
    Sequencer step kind thermal_session: one thermal profile as one sequencer step.

    The same checks as `alems thermal run` at plan time, then the session runs in
    this process. It is a profiling kind: the session records itself (idle window,
    goals, pauses, cooling tail), so the sequencer adds no measured run around it,
    and every goal run it saves is linked to the sequencer attempt.
    """

    KIND = "thermal_session"
    MEASUREMENT = "profiling"
    PARAMS = {"profile": {"type": "string", "required": True}}

    @classmethod
    def validate(cls, params):
        # type: (Dict[str, Any]) -> List[str]
        """Missing parameter, missing file, or the profile's own plan errors (dry run)."""
        errors = super(ThermalSessionStep, cls).validate(params)
        if errors:
            return errors
        path = Path(str(params["profile"])).expanduser()
        if not path.is_file():
            return ["thermal_session: profile not found: %s" % path]
        try:
            dry_run(_load(str(path)), 500)
        except (ValueError, OSError) as exc:
            return ["thermal_session: %s" % exc]
        return []

    def is_available(self, step, ctx):
        # type: (Dict[str, Any], Dict[str, Any]) -> Any
        from alems_sdk.sequencer import Availability
        path = Path(str(step["profile"])).expanduser()
        return Availability(True) if path.is_file() else Availability(False, "profile_missing", str(path))

    def measure(self, step, ctx):
        # type: (Dict[str, Any], Dict[str, Any]) -> Dict[str, Any]
        """Run the session; a non-zero exit is a failed step."""
        from alems_sdk.sequencer import StepFailed
        rc = _run_profile(str(Path(str(step["profile"])).expanduser()))
        if rc != 0:
            raise StepFailed("profile_exit", "thermal session exit code %s" % rc)
        return {"exit_code": (rc, None)}
