"""
core/execution/run_kinds.py: run file kinds and run settings.

Every run file declares what it is in its first keys:

    kind: profile | plan | schedule
    kind_version: 1

and in a double extension (name.profile.yaml, name.plan.yaml, name.schedule.yaml),
so editors and tools still see YAML.

Backward compatible: a file without a kind key and with a plain .yaml name (every
file written before kinds) is not declared; check_file() returns None and the run
chooses its path by content, exactly as before. A declared file is checked strictly:
check_file() refuses an unknown kind, a kind that disagrees with the extension, or a
kind that disagrees with the block it needs (plan: session_plan; schedule: schedule;
profile: neither). A double-extension name without a kind key is refused (no file
written before kinds uses that name, so it is a mistake).

Run settings (any kind) say how the loop runs the file:

    run:
      recording: off | continuous     # continuous: idle window, gaps, cooling tail
      gate: none | idle | thermal     # what the loop waits for before each goal
      session_goals: 50               # planned goals per continuous recording

Precedence: the file's run block, then the legacy recording.enabled key, then
the sandbox's config/run_settings.yaml, then the kind default. The resolved
values are returned with their source so a campaign can store and freeze them.
"""
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

KINDS = ("profile", "plan", "schedule")
KIND_VERSION = 1
RECORDING = ("off", "continuous")
GATES = ("none", "idle", "thermal")

# Kind defaults: plain profiles keep today's timing (no gate); schedules keep their idle check.
KIND_DEFAULTS = {
    "profile": {"recording": "off", "gate": "none", "session_goals": 50},
    "plan": {"recording": "off", "gate": "none", "session_goals": 50},
    "schedule": {"recording": "off", "gate": "idle", "session_goals": 50},
}
# The block each kind needs (None: a profile must carry neither plan nor schedule block).
KIND_BLOCK = {"plan": "session_plan", "schedule": "schedule", "profile": None}


class KindError(ValueError):
    """A run file whose kind is missing, unknown or inconsistent; the message names the file."""


def extension_kind(path):
    # type: (Path) -> Optional[str]
    """Kind named by a double extension (x.plan.yaml -> 'plan'); None for a single extension."""
    parts = Path(path).name.split(".")
    if len(parts) >= 3 and parts[-1] in ("yaml", "yml"):
        return parts[-2]
    return None


def load_doc(path):
    # type: (Path) -> Dict[str, Any]
    """YAML mapping of a run file; a file that is not a mapping is refused."""
    with open(path, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh) or {}
    if not isinstance(doc, dict):
        raise KindError("%s: not a YAML mapping" % path)
    return doc


def check_doc(path, doc):
    # type: (Path, Dict[str, Any]) -> Optional[str]
    """
    The declared kind of a loaded run file after every consistency check, or None for a
    file written before kinds (no kind key, plain .yaml name), which runs as before.

    Raises:
        KindError naming the file, the kind found and the kind expected.
    """
    found = doc.get("kind")
    ext = extension_kind(path)
    if found is None:
        if ext is None:
            return None          # file written before kinds: chosen by content, as before
        raise KindError("%s: the name says %s but there is no kind key (expected kind: %s as the first key)"
                        % (path, ext, ext if ext in KINDS else " | ".join(KINDS)))
    if found not in KINDS:
        raise KindError("%s: unknown kind %r (expected one of %s)" % (path, found, ", ".join(KINDS)))
    if doc.get("kind_version") != KIND_VERSION:
        raise KindError("%s: kind_version %r (expected %d)" % (path, doc.get("kind_version"), KIND_VERSION))
    if ext != found:
        # the extension is part of the declaration: name.<kind>.yaml
        raise KindError("%s: kind %s but the file name says %s (expected name.%s.yaml)"
                        % (path, found, ext or "no kind", found))
    _check_block(path, found, doc)
    return found


def _check_block(path, kind, doc):
    # type: (Path, str, Dict[str, Any]) -> None
    """The kind's own block is present and no other kind's block is (a check, not a guess)."""
    need = KIND_BLOCK[kind]
    if need and not doc.get(need):
        raise KindError("%s: kind %s needs a %s block" % (path, kind, need))
    others = [b for k, b in KIND_BLOCK.items() if b and k != kind and doc.get(b)]
    if others:
        raise KindError("%s: kind %s must not carry a %s block" % (path, kind, others[0]))


def check_file(path):
    # type: (Path) -> Optional[str]
    """Load and check a run file; returns its kind, or None for a file written before kinds."""
    return check_doc(Path(path), load_doc(Path(path)))


def sandbox_run_settings():
    # type: () -> Dict[str, Any]
    """run block of config/run_settings.yaml (sandbox copy first, then the engine's); {} if absent."""
    try:
        from core.storage.resolver import resolve_config_file
        p = resolve_config_file("run_settings.yaml")
    except Exception:            # no resolver or no file: the kind defaults apply
        return {}
    if not p or not Path(p).exists():
        return {}
    with open(p, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return dict(data.get("run") or {})


def resolve_run_settings(doc, kind=None, sandbox=None):
    # type: (Dict[str, Any], Optional[str], Optional[Dict[str, Any]]) -> Dict[str, Any]
    """
    Resolved run settings with the source of each value.

    Args:
        doc: the run file mapping.
        kind: its kind; None (an unconverted file on a developer path) counts as profile.
        sandbox: the sandbox run block; None reads config/run_settings.yaml.

    Returns:
        {"recording", "gate", "session_goals", "source": {name: file|legacy|sandbox|kind}}

    Raises:
        KindError for a value outside the allowed set.
    """
    sandbox = sandbox_run_settings() if sandbox is None else sandbox
    own = dict(doc.get("run") or {})
    legacy = doc.get("recording") or {}
    if "recording" not in own and "enabled" in legacy:
        own["recording"] = "continuous" if legacy.get("enabled") else "off"   # old key still honoured
        legacy_used = True
    else:
        legacy_used = False
    base = KIND_DEFAULTS[kind or "profile"]
    out, source = {}, {}
    for key in ("recording", "gate", "session_goals"):
        for name, layer in (("file", own), ("sandbox", sandbox), ("kind", base)):
            if layer.get(key) is not None:
                out[key] = layer[key]
                source[key] = "legacy" if (name == "file" and key == "recording" and legacy_used) else name
                break
    _check_settings(out)
    out["source"] = source
    return out


def _check_settings(s):
    # type: (Dict[str, Any]) -> None
    """Allowed values only; session_goals a whole number of at least 1."""
    if s["recording"] not in RECORDING:
        raise KindError("run.recording %r (expected %s)" % (s["recording"], " | ".join(RECORDING)))
    if s["gate"] not in GATES:
        raise KindError("run.gate %r (expected %s)" % (s["gate"], " | ".join(GATES)))
    n = s["session_goals"]
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise KindError("run.session_goals %r (expected a whole number of at least 1)" % (n,))
