"""
core/utils/firmware_fingerprint.py: platform independent firmware fingerprint.

Firmware (system BIOS, SoC package, embedded controller, USB-C power delivery,
TPM, CPU microcode, GPU VBIOS, Mac boot ROM and SMC, disk firmware) changes the
power and thermal behaviour of a machine, so it is a measurement condition.
This module reads it once per process and stores one firmware_config row per
distinct firmware state (method firmware_fingerprint_v1).

Sources are chosen by platform_class from config/firmware_sources.yaml (default
map below). Every source is optional: a missing tool, a missing sudo rule or a
failure is recorded as unavailable or failed in sources_json and never raised.
Serial numbers and UUIDs are removed before anything is stored.
"""
from __future__ import annotations

import hashlib
import json
import logging
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

METHOD_ID = "firmware_fingerprint_v1"

# Fields that define a firmware state. gpu_driver is software, so it is stored
# but kept out of the identity (a driver update is not a firmware change).
IDENTITY_FIELDS = (
    "bios_version", "bios_date", "soc_firmware_version", "ec_version",
    "pd_firmware_version", "tpm_firmware_version", "cpu_microcode",
    "gpu_vbios", "smc_version", "boot_rom_version", "storage_firmware_json",
)
ALL_FIELDS = IDENTITY_FIELDS + ("bios_vendor", "gpu_driver")

# Default source order per platform_class; first source that gives a field wins.
DEFAULT_SOURCES: Dict[str, List[str]] = {
    "nvidia_grace": ["dmi_sysfs", "dmi_type45", "fwupd", "nvidia_smi", "tpm_sysfs"],
    "linux": ["dmi_sysfs", "fwupd", "microcode", "nvidia_smi", "tpm_sysfs"],
    "darwin": ["system_profiler"],
}
SOURCES_FILE = Path("config/firmware_sources.yaml")
CMD_TIMEOUT_S = {"fwupd": 10, "dmi_type45": 5, "nvidia_smi": 5, "system_profiler": 15}
_SECRET_KEY = re.compile(r"serial|uuid|udid", re.IGNORECASE)
# fwupd also lists Secure Boot key stores and revocation lists; they are not
# firmware that runs on the machine, so they are left out of firmware_json
_FWUPD_SKIP = re.compile(r"\bCA$|KEK|Key Exchange Key|Platform Key|Signature Database|"
                         r"\bdbx\b|^SBAT$", re.IGNORECASE)

_CACHE: Optional[Dict[str, Any]] = None  # one fingerprint per process


def _run(cmd: List[str], timeout: int) -> Tuple[Optional[str], Optional[str]]:
    """Run a command; return (stdout, None) or (None, reason). Never raises."""
    if not shutil.which(cmd[0]):
        return None, "%s not installed" % cmd[0]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "timeout after %d s" % timeout
    except Exception as exc:  # unexpected OS error: report, do not raise (DC-3)
        return None, "error: %s" % exc
    if out.returncode != 0:
        # keep the first line of stderr as the reason, it names the real cause
        return None, "exit %d: %s" % (out.returncode, (out.stderr or "").strip()[:120])
    return out.stdout, None


def _read(path: str) -> Optional[str]:
    """Read a small sysfs/proc file; None if absent or unreadable."""
    try:
        return Path(path).read_text().strip() or None
    except OSError:
        return None


def _scrub(obj: Any) -> Any:
    """Remove serial numbers and UUIDs anywhere in a nested structure."""
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items() if not _SECRET_KEY.search(str(k))}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    return obj


def src_dmi_sysfs() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Linux system firmware from /sys/class/dmi/id (no root needed)."""
    base = "/sys/class/dmi/id/"
    fields = {"bios_vendor": _read(base + "bios_vendor"),
              "bios_version": _read(base + "bios_version"),
              "bios_date": _read(base + "bios_date")}
    if not any(fields.values()):
        return {}, {"status": "unavailable", "reason": "no /sys/class/dmi/id"}
    return fields, {"status": "ok"}


def parse_type45(text: str) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    """Parse `dmidecode -t 45` text into named fields plus the full component list."""
    comps, name = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Firmware Component Name:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Firmware Version:") and name:
            comps.append({"name": name, "version": line.split(":", 1)[1].strip()})
            name = None
    pick = lambda n: [c["version"] for c in comps if c["name"] == n]  # noqa: E731
    pd = pick("PD Firmware")
    fields = {"soc_firmware_version": (pick("FLASH") or [None])[0],
              "ec_version": (pick("EC Firmware") or [None])[0],
              "pd_firmware_version": "; ".join(pd) if pd else None,
              "tpm_firmware_version": (pick("TPM Firmware") or [None])[0]}
    return fields, comps


def src_dmi_type45() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """SMBIOS type 45 firmware inventory (root): sudo -n with the fix_permissions rule."""
    path = shutil.which("dmidecode") or "/usr/sbin/dmidecode"
    out, reason = _run(["sudo", "-n", path, "-t", "45"], CMD_TIMEOUT_S["dmi_type45"])
    if out is None:
        # most often the sudoers rule is missing: say how to add it
        return {}, {"status": "unavailable", "reason": "%s (add the user to group alems: sudo usermod -aG alems $USER, or run scripts/fix_permissions.sh)" % reason}
    fields, comps = parse_type45(out)
    return fields, {"status": "ok", "components": comps}


def parse_fwupd(data: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Map fwupd devices to fields: embedded controller and storage firmware."""
    devices, storage, fields = [], [], {}
    for d in data.get("Devices", []):
        name, ver = d.get("Name"), d.get("Version")
        if name and _FWUPD_SKIP.search(name):
            continue  # Secure Boot certificate or revocation list, not firmware
        if name and name.strip().upper() == "TPM" and ver:
            fields["tpm_firmware_version"] = ver  # TPM firmware as fwupd reports it
        devices.append({"name": name, "version": ver, "summary": d.get("Summary")})
        if name and "embedded controller" in name.lower():
            fields["ec_version"] = ver
        summary = (d.get("Summary") or "").lower()
        if any(k in summary for k in ("drive", "ssd", "scsi", "nvm", "disk")):
            storage.append({"model": name, "firmware": ver})
    if storage:
        fields["storage_firmware_json"] = json.dumps(storage, sort_keys=True)
    return fields, devices


def src_fwupd() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """fwupd device list (no root when the daemon runs)."""
    out, reason = _run(["fwupdmgr", "get-devices", "--json"], CMD_TIMEOUT_S["fwupd"])
    if out is None:
        return {}, {"status": "unavailable", "reason": reason}
    try:
        fields, devices = parse_fwupd(json.loads(out))
    except ValueError as exc:
        return {}, {"status": "failed", "reason": "bad json: %s" % exc}
    return fields, {"status": "ok", "devices": devices}


def src_microcode() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """CPU microcode revision from /proc/cpuinfo (x86 and AMD)."""
    text = _read("/proc/cpuinfo") or ""
    m = re.search(r"^microcode\s*:\s*(\S+)", text, re.MULTILINE)
    if not m:
        return {}, {"status": "unavailable", "reason": "no microcode field"}
    return {"cpu_microcode": m.group(1)}, {"status": "ok"}


def src_nvidia_smi() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """NVIDIA driver and VBIOS of the first GPU."""
    out, reason = _run(["nvidia-smi", "--query-gpu=driver_version,vbios_version",
                        "--format=csv,noheader"], CMD_TIMEOUT_S["nvidia_smi"])
    if out is None:
        return {}, {"status": "unavailable", "reason": reason}
    parts = [p.strip() for p in out.splitlines()[0].split(",")] if out.strip() else []
    if len(parts) < 2:
        return {}, {"status": "failed", "reason": "unexpected output"}
    vbios = None if parts[1] in ("[N/A]", "N/A", "") else parts[1]
    return {"gpu_driver": parts[0], "gpu_vbios": vbios}, {"status": "ok"}


def src_tpm_sysfs() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """TPM presence and major version (firmware version comes from type 45 where present)."""
    major = _read("/sys/class/tpm/tpm0/tpm_version_major")
    if major is None:
        return {}, {"status": "unavailable", "reason": "no /sys/class/tpm/tpm0"}
    return {}, {"status": "ok", "tpm_version_major": major}


def parse_system_profiler(data: Dict[str, Any]) -> Dict[str, Any]:
    """Mac firmware fields from `system_profiler SPHardwareDataType -json`."""
    hw = (data.get("SPHardwareDataType") or [{}])[0]
    return {"boot_rom_version": hw.get("boot_rom_version"),
            "smc_version": hw.get("SMC_version_system") or hw.get("smc_version_system")}


def src_system_profiler() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """macOS system firmware (boot ROM) and SMC (Intel Macs)."""
    out, reason = _run(["system_profiler", "SPHardwareDataType", "-json"],
                       CMD_TIMEOUT_S["system_profiler"])
    if out is None:
        return {}, {"status": "unavailable", "reason": reason}
    try:
        data = json.loads(out)
    except ValueError as exc:
        return {}, {"status": "failed", "reason": "bad json: %s" % exc}
    return parse_system_profiler(data), {"status": "ok", "hardware": _scrub(data)}


SOURCES = {"dmi_sysfs": src_dmi_sysfs, "dmi_type45": src_dmi_type45, "fwupd": src_fwupd,
           "microcode": src_microcode, "nvidia_smi": src_nvidia_smi,
           "tpm_sysfs": src_tpm_sysfs, "system_profiler": src_system_profiler}


def source_list(platform_class: Optional[str]) -> List[str]:
    """Sources for this platform: config file entry, else default by class, else by OS."""
    try:
        import yaml  # optional; the default map is used without it
        cfg = yaml.safe_load(SOURCES_FILE.read_text()) if SOURCES_FILE.exists() else {}
    except Exception as exc:
        logger.warning("firmware_sources.yaml unreadable, defaults used: %s", exc)
        cfg = {}
    table = {**DEFAULT_SOURCES, **((cfg or {}).get("platforms") or {})}
    if platform_class in table:
        return list(table[platform_class])
    return list(table["darwin" if platform.system() == "Darwin" else "linux"])


def fingerprint_hash(fields: Dict[str, Any]) -> str:
    """Stable 16 hex identity over IDENTITY_FIELDS (canonical sorted JSON)."""
    ident = {k: fields.get(k) for k in IDENTITY_FIELDS}
    return hashlib.sha256(json.dumps(ident, sort_keys=True).encode()).hexdigest()[:16]


def collect(platform_class: Optional[str] = None, refresh: bool = False) -> Dict[str, Any]:
    """Read all sources for this platform once per process; return the fingerprint dict."""
    global _CACHE
    if _CACHE is not None and not refresh:
        return _CACHE
    fields: Dict[str, Any] = {k: None for k in ALL_FIELDS}
    raw, status = {}, {}
    for name in source_list(platform_class):
        t0 = time.monotonic()
        got, st = SOURCES[name]() if name in SOURCES else ({}, {"status": "skipped", "reason": "unknown source"})
        st["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
        raw[name] = _scrub({**got, **{k: v for k, v in st.items() if k not in ("status", "reason", "elapsed_ms")}})
        status[name] = {k: st.get(k) for k in ("status", "reason", "elapsed_ms")}
        for k, v in got.items():
            if fields.get(k) is None and v not in (None, ""):
                fields[k] = v  # first source in the platform order wins
    fields.update(platform_class=platform_class, hostname=platform.node(), method_id=METHOD_ID,
                  firmware_json=json.dumps(raw, sort_keys=True, default=str),
                  sources_json=json.dumps(status, sort_keys=True),
                  first_seen_utc_ns=time.time_ns())
    fields["firmware_hash"] = fingerprint_hash(fields)
    _CACHE = fields
    return fields


def _diff(old: Dict[str, Any], new: Dict[str, Any]) -> str:
    """Readable list of identity fields that changed."""
    return ", ".join("%s: %s -> %s" % (k, old.get(k), new.get(k))
                     for k in IDENTITY_FIELDS if old.get(k) != new.get(k))


def store(adapter, fp: Optional[Dict[str, Any]]) -> Optional[int]:
    """Get or create the firmware_config row; warn when this host's firmware changed."""
    if not fp or not fp.get("firmware_hash"):
        return None
    rows = adapter.execute("SELECT fw_id FROM firmware_config WHERE firmware_hash = ?",
                           (fp["firmware_hash"],))
    if rows:
        return rows[0]["fw_id"]
    last = adapter.execute("SELECT * FROM firmware_config WHERE hostname = ? "
                           "ORDER BY fw_id DESC LIMIT 1", (fp.get("hostname"),))
    fp = dict(fp, backfilled=fp.get("backfilled") or 0)  # v146: a live capture is never a backfill
    fw_id = adapter.insert_firmware_config(fp)
    if last:
        logger.warning("firmware changed since the last recorded state (fw_id %s -> %s): %s",
                       last[0]["fw_id"], fw_id, _diff(dict(last[0]), fp))
    return fw_id
