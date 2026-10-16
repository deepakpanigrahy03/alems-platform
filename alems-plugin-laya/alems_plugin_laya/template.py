"""
Template v1 text for Laya decisions, built from a failure state at decision time.

This must produce exactly the text laya_export.py produced for training
(character budget mode), or the served model sees inputs unlike its
training data. scripts/raf/tests/test_laya_template_parity.py checks that.
"""

from typing import Any, Dict, Mapping, Tuple

TEMPLATE_VERSION = "v2"  # must equal laya_export.TEMPLATE_VERSION of the training data
FIXED_NOTICE = "[notice] The previous step failed with an error and is being retried."
BUDGET_TOTAL = 1024
BUDGET_ERROR = 256
BUDGET_USER = 256
CHARS_PER_TOKEN = 4
TRUNC_MARK = " [...] "


def get(obj: Any, key: str, default: Any = None) -> Any:
    """Field from a mapping or an object, so callers may pass either."""
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def count(text: str) -> int:
    """Token estimate used by the export in character budget mode."""
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def cut(text: str, limit: int) -> str:
    """Keep head and tail within limit estimated tokens (same rule as the export)."""
    if limit <= 0:
        return ""
    if count(text) <= limit:
        return text
    keep = limit * CHARS_PER_TOKEN
    while keep > 0:
        half = keep // 2
        cand = text[:half] + TRUNC_MARK + text[-half:]
        if count(cand) <= limit:
            return cand
        keep = int(keep * 0.9)
    return ""


def split_option(option: Any) -> Tuple[str, str]:
    """(depth, cache) from an option given as 'SR_warm', a mapping or an object."""
    if isinstance(option, str):
        depth, _, cache = option.rpartition("_")
        return (depth, cache) if depth else (option, "unknown")
    return str(get(option, "depth")), str(get(option, "cache"))


def render(decision: str, state: Any, option: Any) -> str:
    """
    Template v1 text for one option.

    state fields: cls, point, attempt, error, last_user, last_agent
    (the R6 FailureState carries them; missing text fields become 'none').
    The fixed retry notice is stripped, as in training.
    """
    depth, cache = split_option(option)
    header = ("decision: %s\nclass: %s | point: %s | option: %s,%s | attempt: %d"
              % (decision, get(state, "cls"), get(state, "point"), depth, cache,
                 int(get(state, "attempt", 2))))

    def field(name: str) -> str:
        v = get(state, name) or "none"
        return v.replace("\n" + FIXED_NOTICE, "").replace(FIXED_NOTICE, "")

    error = cut(field("error"), BUDGET_ERROR)
    user = cut(field("last_user"), BUDGET_USER)
    fixed = header + "\nerror: " + error + "\nlast_user: " + user + "\nlast_agent: "
    return fixed + cut(field("last_agent"), BUDGET_TOTAL - count(fixed))
