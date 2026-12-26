"""
Machine setup checks for the doctor (46.22c).

Each returns (level, message, fix) like core.cli.machine_checks. All are WARN
level: they explain a setup problem and its one line fix, never block a run.

  check_shell_function   old "function alems()" left in ~/.bashrc or ~/.zshrc
  check_data_root_agree  .alems-env and ~/.alemsrc name the same data root
  check_detection_fresh  hw_config.json says modeled while a direct energy reader exists
"""
import json
import os
import re
from pathlib import Path
from typing import List, Optional, Tuple

Check = Tuple[str, str, str]

_FUNC_RE = re.compile(r"^\s*function\s+alems\s*\(\)", re.M)
# hwmon device names that give direct energy (detect_hardware.py knows how to use them)
DIRECT_HWMON_NAMES = {"spbm"}


def _engine_root() -> Path:
    from core.observability.locations import ENGINE_ROOT
    return Path(ENGINE_ROOT)


def check_shell_function(home: Optional[Path] = None, engine: Optional[Path] = None) -> Check:
    """The old alems shell function hides the real alems command in sandboxes."""
    home = Path(home or Path.home())
    engine = Path(engine or _engine_root())
    found = []
    for name in (".bashrc", ".zshrc"):
        rc = home / name
        try:
            if rc.is_file() and _FUNC_RE.search(rc.read_text(errors="replace")):
                found.append(str(rc))
        except OSError:
            continue
    if found:
        return ("WARN", "old alems shell function in %s (breaks alems inside sandboxes)" % ", ".join(found),
                "bash %s/scripts/tools/shell_fix.sh, then open a new terminal" % engine)
    return "OK", "no alems shell function in shell rc files", ""


def _value(path: Path, pattern: str) -> Optional[str]:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    vals = re.findall(pattern, text, re.M)
    return vals[-1].strip().strip('"').strip("'") if vals else None


def _expand(raw: str, home: Path) -> str:
    return os.path.expanduser(raw.replace("$HOME", str(home)).replace("${HOME}", str(home)))


def check_data_root_agree(home: Optional[Path] = None, engine: Optional[Path] = None) -> List[Check]:
    """.alems-env (engine) and ~/.alemsrc (user) must name the same data root, written cleanly."""
    home = Path(home or Path.home())
    engine = Path(engine or _engine_root())
    env_raw = _value(engine / ".alems-env", r"^ALEMS_DATA_ROOT=(.+)$")
    rc_raw = _value(home / ".alemsrc", r"^\s*export\s+ALEMS_DATA_ROOT=(.+)$")
    out: List[Check] = []
    for label, raw in (("~/.alemsrc", _value(home / ".alemsrc", r"^\s*export\s+ALEMS_\w+=(.*//.*)$")),):
        if raw and "://" not in raw:
            out.append(("WARN", "%s has a path with a double slash: %s" % (label, raw),
                        "edit ~/.alemsrc and write the path with single slashes"))
    if env_raw is None or rc_raw is None:
        return out
    a = os.path.realpath(_expand(env_raw, home))
    b = os.path.realpath(_expand(rc_raw, home))
    if a != b:
        out.append(("WARN", "data root differs: .alems-env %s, ~/.alemsrc %s" % (a, b),
                    "set the same ALEMS_DATA_ROOT in both (the shell uses ~/.alemsrc)"))
    else:
        out.append(("OK", "data root agrees in .alems-env and ~/.alemsrc", ""))
    return out


def check_detection_fresh(hw_config: Optional[Path] = None, sysfs: Path = Path("/sys")) -> Check:
    """hw_config.json says modeled, but the machine now has a direct energy reader."""
    hw_config = Path(hw_config or (_engine_root() / "config" / "hw_config.json"))
    try:
        mode = json.loads(hw_config.read_text()).get("energy_measurement")
    except (OSError, ValueError):
        return "WARN", "hw_config.json missing or unreadable", "alems dev detect"
    if mode == "direct":
        return "OK", "energy measurement direct", ""
    readers = []
    for name_file in sorted((sysfs / "class" / "hwmon").glob("hwmon*/name")):
        try:
            if name_file.read_text().strip() in DIRECT_HWMON_NAMES:
                readers.append(name_file.read_text().strip())
        except OSError:
            continue
    if (sysfs / "class" / "powercap" / "intel-rapl").exists():
        readers.append("rapl")
    if readers:
        return ("WARN", "hw_config.json says %s, but direct readers exist now: %s" % (mode, ", ".join(readers)),
                "alems dev detect, then recreate sandboxes made before it")
    return "OK", "energy measurement %s (no direct reader on this machine)" % mode, ""


def all_checks() -> List[Check]:
    checks: List[Check] = [check_shell_function()]
    checks += check_data_root_agree()
    checks.append(check_detection_fresh())
    checks += check_gpu_energy()
    return checks


def check_gpu_energy() -> List[Check]:
    """46.23: each GPU backend that is present gives a real energy reading, or says why not."""
    try:
        from core.readers.gpu_probe import probe_machine
        results = probe_machine()
    except Exception as exc:
        return [("WARN", "GPU energy probe failed: %s" % exc, "")]
    if not results:
        return [("OK", "no GPU energy backend on this machine", "")]
    out = []
    for r in results:
        if r.energy_ok:
            out.append(("OK", "GPU energy %s: real reading" % r.source, ""))
        else:
            out.append(("WARN", "GPU energy %s: %s" % (r.source, r.reason),
                        r.fix or "see the reason; other meters (SPBM, RAPL) still measure"))
    return out
