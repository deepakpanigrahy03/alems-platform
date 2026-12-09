"""
Check verdicts, check phases and how results are combined.

Four verdicts only (no 'degrade'). What a verdict means depends on the phase:

    verdict          before_step         during_step                 after_exit
    ok               start               continue                    completion decision
    wait             do not start        NOT ALLOWED -> give_up      hold the next step
    stop_and_resume  treated as wait     stop, wait for ok, resume   resume the same plan
    give_up          stop the campaign   stop workload and campaign  stop the campaign

A check exception, a check that runs past its time limit, or an unknown verdict
is give_up with the error as the reason, never ok.
"""
import threading
from enum import Enum
from typing import Any, Dict, List, Optional

DEFAULT_CHECK_TIMEOUT_S = 10.0   # each check has a time limit; past it the check is give_up


class Verdict(str, Enum):
    """The only verdicts a check may return."""

    OK = "ok"
    WAIT = "wait"
    STOP_AND_RESUME = "stop_and_resume"
    GIVE_UP = "give_up"


class Phase(str, Enum):
    """When a check runs."""

    BEFORE = "before_step"
    DURING = "during_step"
    AFTER = "after_exit"


# Higher number wins when several checks disagree.
PRECEDENCE = {Verdict.OK: 0, Verdict.WAIT: 1, Verdict.STOP_AND_RESUME: 2, Verdict.GIVE_UP: 3}


class CheckResult(object):
    """One check's answer: verdict, a plain-English reason, and the raw readings it used."""

    def __init__(self, check, verdict, reason="", raw=None):
        # type: (str, Verdict, str, Optional[Dict[str, Any]]) -> None
        """Store the answer; raw readings are always kept for the journal."""
        self.check, self.verdict, self.reason = check, verdict, reason
        self.raw = dict(raw or {})

    def to_dict(self):
        # type: () -> Dict[str, Any]
        """JSON form for the journal."""
        return {"check": self.check, "verdict": self.verdict.value, "reason": self.reason, "raw": self.raw}

    def __repr__(self):
        return "CheckResult(%s, %s, %r)" % (self.check, self.verdict.value, self.reason)


def normalise(phase, result):
    # type: (Phase, CheckResult) -> CheckResult
    """
    Apply the phase table to one result.

    Args:
        phase: the phase the check ran in.
        result: the check's own answer.

    Returns:
        The answer the runner acts on (wait during a step becomes give_up;
        stop_and_resume before a step becomes wait).
    """
    if phase == Phase.DURING and result.verdict == Verdict.WAIT:
        # A check must choose stop or ok while a workload runs; waiting would leave it unsupervised.
        return CheckResult(result.check, Verdict.GIVE_UP,
                           "check error: 'wait' is not allowed during a step (%s)" % result.reason, result.raw)
    if phase == Phase.BEFORE and result.verdict == Verdict.STOP_AND_RESUME:
        return CheckResult(result.check, Verdict.WAIT, result.reason, result.raw)
    return result


def combine(phase, results):
    # type: (Phase, List[CheckResult]) -> CheckResult
    """
    Combine normalised results: the highest-precedence verdict wins; on a tie the first one.

    Returns:
        An ok result named 'all' when there are no results.
    """
    if not results:
        return CheckResult("all", Verdict.OK, "no checks")
    best = None  # type: Optional[CheckResult]
    for r in (normalise(phase, x) for x in results):
        if best is None or PRECEDENCE[r.verdict] > PRECEDENCE[best.verdict]:
            best = r
    return best


def run_check(check, phase, ctx, timeout_s=DEFAULT_CHECK_TIMEOUT_S):
    # type: (Any, Phase, Any, float) -> CheckResult
    """
    Run one check with a time limit, turning every failure into give_up.

    The check runs in a daemon thread. A hung check cannot be killed in Python, so its
    thread is left behind; the runner still acts at once on the give_up.

    Returns:
        The check's result, or give_up for an exception, a timeout or an unknown verdict.
    """
    box = {}  # type: Dict[str, Any]

    def _target():
        try:
            box["result"] = check.evaluate(phase, ctx)
        except Exception as e:  # any check bug must stop the campaign, never pass silently
            box["error"] = "%s: %s" % (type(e).__name__, e)

    t = threading.Thread(target=_target, name="check-%s" % check.name, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        return CheckResult(check.name, Verdict.GIVE_UP, "check error: no answer within %.0f s" % timeout_s)
    if "error" in box:
        return CheckResult(check.name, Verdict.GIVE_UP, "check error: %s" % box["error"])
    return _validated(check.name, box.get("result"))


def _validated(name, result):
    # type: (str, Any) -> CheckResult
    """An answer that is not a CheckResult with a known verdict is a check error."""
    if not isinstance(result, CheckResult):
        return CheckResult(name, Verdict.GIVE_UP, "check error: returned %r, not a CheckResult" % (result,))
    if not isinstance(result.verdict, Verdict):
        try:
            result.verdict = Verdict(result.verdict)
        except ValueError:
            return CheckResult(name, Verdict.GIVE_UP, "check error: unknown verdict %r" % (result.verdict,),
                               result.raw)
    return result


def run_checks(checks, phase, ctx, timeout_s=DEFAULT_CHECK_TIMEOUT_S):
    # type: (List[Any], Phase, Any, float) -> List[CheckResult]
    """Run every check for one phase; each is limited separately."""
    return [run_check(c, phase, ctx, timeout_s) for c in checks]
