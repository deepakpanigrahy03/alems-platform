"""
Campaign file: schema check, path checks, definition hash, input snapshot, frozen inputs.

A campaign file is YAML inside the sandbox (campaigns/<name>.yaml):

    campaign: <name>
    machine_profile: <logical profile name, never a hostname>
    steps:
      - server: {engine: vllm, model: <model>, settings: <settings name>}
      - plan: sequence_plans/<plan>.yaml
      - wait: {seconds: 600}            # or {until_checks: true}
    checks: [memory, stall, model_server, other_users]
    retries: {per_plan: 5, per_campaign: 20}
    thermal: {max_interruptions: 10, max_elapsed_h: 24}      # optional
    server_recovery: {attempts: 2, restart: true}           # optional; absent = no recovery
    settings: {memory_floor_pct: 30}                        # optional check thresholds

Everything is checked before anything runs. Plan paths must resolve inside the sandbox.
The resolved configuration is frozen at start: a change on disk afterwards stops the campaign.
"""
import hashlib
import json
import os
import shutil
from typing import Any, Dict, List, Optional

import yaml

TOP_KEYS = {"campaign", "machine_profile", "steps", "checks", "retries", "thermal", "server_recovery", "settings"}
REQUIRED = ("campaign", "machine_profile", "steps")
STEP_KINDS = ("plan", "server", "wait", "calibrate_gate")


class CampaignFileError(ValueError):
    """The campaign file is refused; the message says why."""


def sha256_file(path):
    # type: (str) -> str
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def resolve_inside(sandbox, rel):
    # type: (str, str) -> str
    """Absolute real path of rel, refused when it leaves the sandbox (.., absolute path, symlink)."""
    root = os.path.realpath(sandbox)
    path = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath([root, path]) != root:
        raise CampaignFileError("path %r resolves outside the sandbox" % rel)
    return path


def _check_step(i, step, sandbox):
    # type: (int, Any, str) -> Dict[str, Any]
    """Validate one step and return its normalised form with a stable step id."""
    if not isinstance(step, dict) or len(step) != 1 or next(iter(step)) not in STEP_KINDS:
        raise CampaignFileError("step %d must be exactly one of %s" % (i + 1, ", ".join(STEP_KINDS)))
    kind, body = next(iter(step.items()))
    sid = "%02d-%s" % (i + 1, kind)
    if kind == "plan":
        if not isinstance(body, str):
            raise CampaignFileError("step %d: plan must be a path" % (i + 1))
        path = resolve_inside(sandbox, body)
        if not os.path.isfile(path):
            raise CampaignFileError("step %d: plan not found: %s" % (i + 1, body))
        return {"step_id": sid, "kind": kind, "plan": path, "plan_given": body}
    if kind == "server":
        if not isinstance(body, dict) or not body.get("engine") or not body.get("model"):
            raise CampaignFileError("step %d: server needs engine and model" % (i + 1))
        return {"step_id": sid, "kind": kind, "engine": body["engine"], "model": body["model"],
                "settings": body.get("settings")}
    if kind == "calibrate_gate":
        return _check_calibrate(i, sid, body)
    if not isinstance(body, dict) or not (isinstance(body.get("seconds"), (int, float)) or body.get("until_checks")):
        raise CampaignFileError("step %d: wait needs seconds or until_checks: true" % (i + 1))
    return {"step_id": sid, "kind": kind, "seconds": body.get("seconds"), "until_checks": bool(body.get("until_checks"))}


def _check_counts(raw):
    # type: (Dict[str, Any]) -> Dict[str, Any]
    """Retries and thermal limits must be whole numbers, zero or more."""
    retries = raw.get("retries") or {}
    out = {"per_plan": retries.get("per_plan", 5), "per_campaign": retries.get("per_campaign", 20)}
    for k, v in out.items():
        if not isinstance(v, int) or v < 0:
            raise CampaignFileError("retries.%s must be a whole number >= 0" % k)
    thermal = raw.get("thermal") or {}
    if not isinstance(thermal, dict) or set(thermal) - {"max_interruptions", "max_elapsed_h"}:
        raise CampaignFileError("thermal accepts only max_interruptions and max_elapsed_h")
    return {"retries": out, "thermal": thermal}


def load_campaign(path, sandbox):
    # type: (str, str) -> Dict[str, Any]
    """
    Read and check a campaign file.

    Returns:
        The resolved configuration, including 'definition_sha256' and 'source_path'.
    Raises:
        CampaignFileError with a plain reason on any schema or path problem.
    """
    src = resolve_inside(sandbox, path)   # an absolute path is accepted only when it lies inside the sandbox
    try:
        with open(src) as f:
            raw = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        raise CampaignFileError("cannot read campaign file: %s" % e)
    if not isinstance(raw, dict):
        raise CampaignFileError("campaign file must be a mapping")
    unknown = sorted(set(raw) - TOP_KEYS)
    if unknown:
        raise CampaignFileError("unknown keys: %s" % ", ".join(unknown))
    for k in REQUIRED:
        if not raw.get(k):
            raise CampaignFileError("missing '%s'" % k)
    if not isinstance(raw["steps"], list):
        raise CampaignFileError("steps must be a list")
    cfg = {"campaign": str(raw["campaign"]), "machine_profile": str(raw["machine_profile"]),
           "steps": [_check_step(i, s, sandbox) for i, s in enumerate(raw["steps"])],
           "checks": list(raw.get("checks") or []), "server_recovery": raw.get("server_recovery"),
           "settings": dict(raw.get("settings") or {}), "source_path": src}
    cfg.update(_check_counts(raw))
    cfg["definition_sha256"] = hashlib.sha256(json.dumps(
        {k: v for k, v in cfg.items() if k != "source_path"}, sort_keys=True).encode()).hexdigest()
    return cfg


def input_files(cfg):
    # type: (Dict[str, Any]) -> List[str]
    """Every file the campaign depends on: the campaign file and each plan."""
    return [cfg["source_path"]] + [s["plan"] for s in cfg["steps"] if s["kind"] == "plan"]


def make_snapshot(cfg, out_dir, extra=None):
    # type: (Dict[str, Any], str, Optional[Dict[str, Any]]) -> Dict[str, Any]
    """
    Copy every input file into out_dir and write manifest.json with content hashes.

    extra: further facts to store (settings, software revision, watchdog profile and status).
    Returns:
        The manifest (also written to out_dir/manifest.json).
    """
    os.makedirs(out_dir, exist_ok=True)
    files = {}
    for i, p in enumerate(input_files(cfg)):
        dst = os.path.join(out_dir, "%02d_%s" % (i, os.path.basename(p)))
        shutil.copy2(p, dst)   # a copy, by design: the snapshot must survive later edits of the source
        files[p] = sha256_file(p)
    manifest = {"definition_sha256": cfg["definition_sha256"], "files": files, "config": cfg, "extra": extra or {}}
    with open(os.path.join(out_dir, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True, default=str)
    return manifest


def changed_inputs(manifest):
    # type: (Dict[str, Any]) -> List[str]
    """Input files whose content changed (or vanished) since the snapshot."""
    out = []
    for p, h in manifest["files"].items():
        if not os.path.isfile(p) or sha256_file(p) != h:
            out.append(p)
    return out


def _check_calibrate(i, sid, body):
    # type: (int, str, Any) -> Dict[str, Any]
    """calibrate_gate step: optional positive settle_s, measure_s, interval_s (seconds)."""
    from core.campaign.gate import CALIBRATE_DEFAULTS
    body = body or {}
    if not isinstance(body, dict) or set(body) - set(CALIBRATE_DEFAULTS):
        raise CampaignFileError("step %d: calibrate_gate accepts only %s" % (i + 1, ", ".join(CALIBRATE_DEFAULTS)))
    out = dict(CALIBRATE_DEFAULTS, **body)
    for k, v in out.items():
        if not isinstance(v, (int, float)) or v <= 0:
            raise CampaignFileError("step %d: calibrate_gate %s must be a positive number" % (i + 1, k))
    return dict({"step_id": sid, "kind": "calibrate_gate"}, **out)
