-- migrations/schema/v143_firmware_config.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1). Applies to: ALL platforms.
-- Firmware is a measurement condition (system firmware, SoC package, embedded controller,
-- USB-C power delivery, TPM, CPU microcode, GPU VBIOS, Mac boot ROM and SMC, disk firmware).
-- Root cause: firmware was not recorded; runs before and after a firmware update could only
-- be told apart by a hand written time cutoff. firmware_config holds one row per distinct
-- firmware state, never updated or deleted. environment_config.fw_id gives every experiment
-- its firmware state (firmware_hash is part of env_hash); hardware_config.fw_id is the
-- machine's current state. Missing values are NULL. Method firmware_fingerprint_v1.
-- Matching CREATE in core/database/schema.py and _col_additions in sqlite_adapter.py (SC-2, MSC-5).

CREATE TABLE IF NOT EXISTS firmware_config (
    fw_id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    firmware_hash          TEXT    UNIQUE NOT NULL,   -- sha256 (16 hex) of the identity fields
    hostname               TEXT,
    platform_class         TEXT,                      -- from hw_config.json
    bios_vendor            TEXT,
    bios_version           TEXT,
    bios_date              TEXT,
    soc_firmware_version   TEXT,                      -- SoC package (GB10: SMBIOS type 45 FLASH)
    ec_version             TEXT,                      -- embedded controller
    pd_firmware_version    TEXT,                      -- USB-C power delivery, all controllers
    tpm_firmware_version   TEXT,
    cpu_microcode          TEXT,
    gpu_driver             TEXT,                      -- stored, not part of the identity
    gpu_vbios              TEXT,
    smc_version            TEXT,                      -- Mac
    boot_rom_version       TEXT,                      -- Mac system firmware
    storage_firmware_json  TEXT,                      -- [{model, firmware}], serials removed
    firmware_json          TEXT,                      -- raw fields of every source, serials removed
    sources_json           TEXT,                      -- per source: status, reason, elapsed_ms
    method_id              TEXT,
    first_seen_utc_ns      INTEGER,
    created_at             TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_firmware_config_host ON firmware_config(hostname, fw_id);

ALTER TABLE environment_config ADD COLUMN fw_id INTEGER REFERENCES firmware_config(fw_id);
ALTER TABLE hardware_config ADD COLUMN fw_id INTEGER REFERENCES firmware_config(fw_id);
