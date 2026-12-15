"""Firmware fingerprint (firmware_fingerprint_v1): parsers, platform sources, hash, store."""
import json
import sqlite3

import pytest

import core.utils.firmware_fingerprint as F

TYPE45_GB10 = """
Firmware Inventory Information
	Firmware Component Name: FLASH
	Firmware Version: SBP:R:2.155.11
Firmware Inventory Information
	Firmware Component Name: EC Firmware
	Firmware Version: 3.5.8
Firmware Inventory Information
	Firmware Component Name: PD Firmware
	Firmware Version: PD0 FW1: 5.22, FW2: 5.22
Firmware Inventory Information
	Firmware Component Name: PD Firmware
	Firmware Version: PD1 FW1: 5.22, FW2: 5.22
Firmware Inventory Information
	Firmware Component Name: TPM Firmware
	Firmware Version: 7.516.1
"""
FWUPD = {"Devices": [
    {"Name": "Embedded Controller", "Version": "0x03000508", "Summary": "UEFI System Resource Table device"},
    {"Name": "MZALC4T0HBL1-00B07", "Version": "NXHB202Q", "Summary": "NVM Express solid state drive",
     "Serial": "S8C2NG0YB01087"}]}
MAC = {"SPHardwareDataType": [{"boot_rom_version": "11881.1.1", "serial_number": "C02XXXX",
                                "platform_UUID": "ABC", "chip_type": "Apple M4"}]}


def test_type45_parse_gb10():
    fields, comps = F.parse_type45(TYPE45_GB10)
    assert fields["soc_firmware_version"] == "SBP:R:2.155.11"
    assert fields["ec_version"] == "3.5.8"
    assert fields["pd_firmware_version"] == "PD0 FW1: 5.22, FW2: 5.22; PD1 FW1: 5.22, FW2: 5.22"
    assert fields["tpm_firmware_version"] == "7.516.1"
    assert len(comps) == 5


def test_fwupd_parse_and_scrub():
    fields, devices = F.parse_fwupd(FWUPD)
    assert fields["ec_version"] == "0x03000508"
    assert json.loads(fields["storage_firmware_json"]) == [{"model": "MZALC4T0HBL1-00B07", "firmware": "NXHB202Q"}]
    assert "S8C2NG0YB01087" not in json.dumps(F._scrub(FWUPD))


def test_fwupd_tpm_and_cert_filter():
    data = {"Devices": [{"Name": "TPM", "Version": "1.258.0.0"}, {"Name": "KEK CA", "Version": "2023"},
                        {"Name": "UEFI dbx", "Version": "20260707", "Summary": "UEFI revocation database"},
                        {"Name": "SBAT", "Version": "1.7.4"}, {"Name": "Windows UEFI CA", "Version": "2023"},
                        {"Name": "System Firmware", "Version": "0.1.56"}]}
    fields, devices = F.parse_fwupd(data)
    assert fields["tpm_firmware_version"] == "1.258.0.0"
    assert [d["name"] for d in devices] == ["TPM", "System Firmware"]


def test_mac_parse_and_scrub():
    assert F.parse_system_profiler(MAC)["boot_rom_version"] == "11881.1.1"
    s = json.dumps(F._scrub(MAC))
    assert "C02XXXX" not in s and "ABC" not in s and "Apple M4" in s


def _fake(monkeypatch, plat, results):
    """Replace every source with fixed results; force the source list."""
    for name in F.SOURCES:
        monkeypatch.setitem(F.SOURCES, name, (lambda r=results.get(name): r or ({}, {"status": "unavailable", "reason": "absent"})))
    monkeypatch.setattr(F, "_CACHE", None)


def test_gb10_precedence_type45_over_fwupd(monkeypatch):
    t45, _ = F.parse_type45(TYPE45_GB10)
    _fake(monkeypatch, "nvidia_grace", {"dmi_type45": (t45, {"status": "ok"}),
                                        "fwupd": ({"ec_version": "0x03000508"}, {"status": "ok"}),
                                        "dmi_sysfs": ({"bios_version": "5.36_0ACUM08"}, {"status": "ok"})})
    fp = F.collect("nvidia_grace", refresh=True)
    assert fp["ec_version"] == "3.5.8" and fp["bios_version"] == "5.36_0ACUM08"
    assert json.loads(fp["sources_json"])["nvidia_smi"]["status"] == "unavailable"


def test_x86_uses_microcode_not_type45(monkeypatch):
    assert "dmi_type45" not in F.source_list("intel_x86")
    assert "microcode" in F.source_list("intel_x86")


def test_nothing_available_is_all_null(monkeypatch):
    _fake(monkeypatch, "linux", {})
    fp = F.collect("unknown_class", refresh=True)
    assert all(fp[k] is None for k in F.IDENTITY_FIELDS)
    assert fp["firmware_hash"]  # still a stable identity (the all-NULL state)


def test_hash_ignores_driver_and_time():
    a = {"ec_version": "3.5.8", "gpu_driver": "580.1", "first_seen_utc_ns": 1}
    b = {"ec_version": "3.5.8", "gpu_driver": "590.9", "first_seen_utc_ns": 2}
    c = {"ec_version": "2.75.3"}
    assert F.fingerprint_hash(a) == F.fingerprint_hash(b) != F.fingerprint_hash(c)


class _Adapter:
    """Minimal adapter: execute returns rows as dicts, insert_firmware_config like sqlite_adapter."""
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        from core.database.schema import CREATE_FIRMWARE_CONFIG
        self.conn.executescript(CREATE_FIRMWARE_CONFIG)

    def execute(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def insert_firmware_config(self, fp):
        # same statement as the adapter method; the real method is exercised by the live run
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(firmware_config)")
                if r[1] not in ("fw_id", "created_at")]
        cur = self.conn.execute("INSERT INTO firmware_config (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                                tuple(fp.get(c) for c in cols))
        return cur.lastrowid


def test_store_get_or_create_and_change_warning(caplog):
    ad = _Adapter()
    old = {**{k: None for k in F.ALL_FIELDS}, "ec_version": "2.75.3", "hostname": "h"}
    old["firmware_hash"] = F.fingerprint_hash(old)
    new = {**old, "ec_version": "3.5.8"}
    new["firmware_hash"] = F.fingerprint_hash(new)
    a = F.store(ad, old)
    assert F.store(ad, old) == a
    b = F.store(ad, new)
    assert b != a
    assert "ec_version: 2.75.3 -> 3.5.8" in caplog.text
    assert F.store(ad, None) is None
