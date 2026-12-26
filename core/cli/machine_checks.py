"""
Machine level health checks shared by `alems doctor` and `alems sandbox doctor`.

Every check takes the paths it inspects (store, sandbox) and returns
(level, message, fix): level OK, WARN or FAIL. Nothing reads global state beyond
the environment, so the same checks serve the engine repo and any sandbox.
"""
import os
import sqlite3
from pathlib import Path
from typing import List, Optional, Tuple

from core.observability.locations import ENGINE_ROOT

Check = Tuple[str, str, str]  # (level, message, fix)


def engine_scope() -> Optional[Path]:
    """Engine root when alems was called from inside it, else None (caller dir from scripts/alems)."""
    caller = os.environ.get("ALEMS_CALLER_DIR") or os.getcwd()
    here = Path(caller).resolve()
    root = ENGINE_ROOT.resolve()
    return root if here == root or root in here.parents else None


def check_data_root() -> Check:
    """ALEMS_DATA_ROOT set, present, and outside the engine folder (symlinks followed)."""
    fix = "set ALEMS_DATA_ROOT=~/alems-data in ~/.alemsrc and .alems-env"
    value = os.environ.get("ALEMS_DATA_ROOT")
    if not value:
        return "FAIL", "ALEMS_DATA_ROOT not set", fix
    real = Path(value).expanduser().resolve()
    root = ENGINE_ROOT.resolve()
    if real == root or root in real.parents:
        # stores and logs inside the engine are refused at run time (x86, 2026-12-07)
        return "FAIL", "data root %s is inside the engine folder" % real, fix + ", then mv the store there"
    if not real.is_dir():
        return "FAIL", "data root %s does not exist" % real, "mkdir -p %s" % real
    return "OK", "data root %s" % real, ""


def check_store(store: Optional[str]) -> Check:
    """Store present and its schema version readable; the reason when not."""
    from core.cli import dev_status
    path = store or dev_status._store()
    if str(path).startswith("unresolved"):
        return "FAIL", "store %s" % path, "set ALEMS_DATA_ROOT, then bash scripts/install.sh"
    version = dev_status._schema(str(path))
    if version is None:
        return "FAIL", "store %s: %s" % (path, dev_status._schema_reason(str(path))), "see the reason"
    return "OK", "store %s at schema v%d" % (path, version), ""


def check_migrations(store: Optional[str]) -> List[Check]:
    """Gaps (fillable or not), pending and foreign schema migrations of the store."""
    from core.cli import dev_status
    from scripts.tools import alems_migrate as am
    path = Path(store or dev_status._store())
    if not path.is_file():
        return []  # check_store already failed with the reason
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        applied = am.applied_versions(con, "schema")
    except Exception as exc:  # noqa: BLE001  report, never raise
        return [("WARN", "migration history unreadable: %s" % exc, "alems dev migrate --run")]
    finally:
        con.close()
    repo = am.discover_repo_files(am.SCHEMA_DIR, "v")
    gaps, extra = am.check_gaps_and_extras(applied, set(repo))
    out = []
    if gaps:
        unsafe = am._unsafe_gap_statements(repo, gaps)
        level = "FAIL" if unsafe else "WARN"
        why = ("not fillable: %s" % "; ".join(unsafe)) if unsafe else "additive, migrate fills it"
        out.append((level, "migration gap %s (%s)" % (sorted(gaps), why), "alems dev migrate --run"))
    pending = sorted(set(repo) - applied - gaps)
    if pending:
        out.append(("WARN", "pending migrations %s" % pending, "alems dev migrate --run"))
    if extra:
        out.append(("FAIL", "store has migrations not in this checkout %s" % sorted(extra),
                    "check the branch: git status, then pull main"))
    return out or [("OK", "migrations complete", "")]


def check_plugins() -> Check:
    """Every plugin folder in the engine is installed in this venv."""
    from core.cli import dev_status
    missing = [name for name, ok in dev_status._plugins(ENGINE_ROOT) if not ok]
    if missing:
        return "FAIL", "plugins missing: %s" % ", ".join(missing), "alems dev install-plugins"
    return "OK", "all plugins installed", ""


def check_engine_env() -> Check:
    """Engine environment as status sees it; a shared venv of another checkout is a WARN, not a fix."""
    from core.cli import dev_status
    env = dev_status.engine_environment(ENGINE_ROOT)
    if getattr(env, "ok", True):
        return "OK", "engine environment consistent", ""
    problems = "; ".join(getattr(env, "problems", None) or ["unknown problem"])
    venv_python = Path(getattr(env, "python", "") or "").absolute()  # never resolve: a venv python links to the system one
    root = ENGINE_ROOT.resolve()
    if root not in venv_python.parents:
        # This checkout runs on another checkout's venv (a worktree): the SDK is that
        # venv's by design. Reinstalling here would repoint the shared venv and every
        # batch running on it, so never suggest it.
        return ("WARN", "shared venv %s: %s" % (venv_python, problems),
                "expected for a worktree; never pip install into a shared venv "
                "(for an own venv: python3 -m venv venv inside this checkout)")
    return "FAIL", "engine environment: %s" % problems, "pip install -e alems-sdk"

def _yaml(path: Path) -> dict:
    """Parsed YAML file, or {} when missing or unreadable."""
    import yaml
    try:
        return yaml.safe_load(path.read_text()) or {}
    except Exception:  # noqa: BLE001  drift check reports, never raises
        return {}


def check_config_drift(sandbox: Optional[Path]) -> List[Check]:
    """Sandbox config missing engine providers or tasks (the 2026-12-05 skipped batch)."""
    if sandbox is None:
        return []
    out = []
    eng, sbx = ENGINE_ROOT / "config", Path(sandbox) / "config"
    prov = sorted(set(_yaml(eng / "models.yaml").get("providers", {}) or {})
                  - set(_yaml(sbx / "models.yaml").get("providers", {}) or {}))
    if prov and (sbx / "models.yaml").exists():
        out.append(("WARN", "sandbox models.yaml lacks engine providers: %s" % ", ".join(prov),
                    "copy those entries from %s" % (eng / "models.yaml")))
    ids = lambda d: {t.get("id") for t in (d.get("tasks", []) if isinstance(d, dict) else []) if isinstance(t, dict)}
    tasks = sorted(ids(_yaml(eng / "tasks.yaml")) - ids(_yaml(sbx / "tasks.yaml")) - {None})
    if tasks and (sbx / "tasks.yaml").exists():
        out.append(("WARN", "sandbox tasks.yaml lacks %d engine tasks (first: %s)" % (len(tasks), tasks[0]),
                    "copy them from %s if this sandbox should run them" % (eng / "tasks.yaml")))
    return out or [("OK", "sandbox config has every engine provider and task", "")]


def check_venv(pinned_python: Optional[str] = None) -> Check:
    """
    The running venv is the expected one.

    Args:
        pinned_python: alems.lock python of the sandbox (its engine's venv), or None in
            the engine repo, where the expected venv is this checkout's own venv/.
    """
    import sys
    if pinned_python:
        expected = Path(pinned_python).parent.parent  # <venv>/bin/python -> <venv>
        fix = "activate the pinned engine's venv: source %s/bin/activate" % expected
    else:
        expected = ENGINE_ROOT / "venv"
        fix = ("create this checkout's venv: python3 -m venv venv && source venv/bin/activate "
               "&& pip install -e alems-sdk -e . (never pip install into another checkout's venv)")
    running = Path(sys.prefix)
    # folders, resolved: a venv python is a link to the system interpreter, so files always match
    if running.resolve() != expected.resolve():
        return "FAIL", "running venv %s, expected %s" % (running, expected), fix
    return "OK", "venv %s" % running, ""


def run_all(store: Optional[str] = None, sandbox: Optional[Path] = None,
            pinned_python: Optional[str] = None) -> int:
    """Print every machine check; return the number of FAIL lines."""
    checks = [check_venv(pinned_python), check_data_root(), check_store(store and str(store))]
    checks += check_migrations(store and str(store))
    checks += [check_plugins(), check_engine_env()]
    checks += check_config_drift(sandbox)
    # 46.22c: setup checks (old shell function, data root agreement, stale detection)
    from core.cli import setup_checks
    checks += setup_checks.all_checks()
    for level, message, fix in checks:
        print("%-5s %s" % (level + ":", message))
        if fix and level != "OK":
            print("      fix: %s" % fix)
    return sum(1 for c in checks if c[0] == "FAIL")
