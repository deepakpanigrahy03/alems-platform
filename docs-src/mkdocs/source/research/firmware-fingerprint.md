# Firmware Fingerprint

---
**Method ID:** firmware_fingerprint_v1
**Schema version:** 143 (firmware_config, environment_config.fw_id, hardware_config.fw_id)
**Platforms verified:** NVIDIA Grace GB10 (aarch64). Intel x86_64, AMD x86_64 and Apple Silicon: unit tested, live check pending.
**Status:** REVIEW
**Last updated:** 2026-12-15
---

## Why firmware is recorded

Firmware decides how a machine manages power and heat: the embedded controller (EC) sets fan curves and protective power offs, the SoC package and BIOS set power limits, the USB-C power delivery (PD) firmware sets how much power the adapter may deliver, and CPU microcode and GPU VBIOS change clocks.
A firmware update is therefore a change of measurement condition, just like a new kernel or a new driver.
On 2026-12-15 the GN100 (GB10) went through three firmware states within one hour; before this method, runs from the two sides could only be split by a hand written time.

## Firmware Fingerprint { #firmware-fingerprint-v1 }

At every experiment start A-LEMS reads the firmware of the machine once per process and stores it.

**What is read, per platform.** The source list comes from `config/firmware_sources.yaml`, chosen by `platform_class` in `hw_config.json`; a class that is not listed falls back to the Linux or macOS default.

| Source | Platforms | Fields | Root |
|---|---|---|---|
| `dmi_sysfs` | Linux | bios_vendor, bios_version, bios_date | no |
| `dmi_type45` | GB10 | soc_firmware_version (FLASH), ec_version, pd_firmware_version, tpm_firmware_version | sudo rule from `scripts/fix_permissions.sh` |
| `fwupd` | Linux | ec_version, storage_firmware_json | no |
| `microcode` | Intel, AMD | cpu_microcode | no |
| `nvidia_smi` | NVIDIA GPU | gpu_driver, gpu_vbios | no |
| `tpm_sysfs` | Linux | TPM presence (raw only) | no |
| `system_profiler` | macOS | boot_rom_version, smc_version | no |

The first source in the list that reports a field wins (on GB10 the SMBIOS type 45 inventory before fwupd); every source's raw values are kept in `firmware_json`.
A missing tool, a missing sudo rule or a failure never stops a run: the source is marked `unavailable` or `failed` with the reason in `sources_json`, and its fields stay NULL.
Serial numbers and UUIDs are removed before anything is stored.

**Identity.** The firmware state is identified by

$$h = \mathrm{sha256}\big(\mathrm{canon}(F_{id})\big)_{[0:16]}$$

where $F_{id}$ holds bios_version, bios_date, soc_firmware_version, ec_version, pd_firmware_version, tpm_firmware_version, cpu_microcode, gpu_vbios, smc_version, boot_rom_version and the storage firmware list, serialized as sorted JSON.
The GPU driver is stored but not part of the identity, because it is software.

**Storage.** `firmware_config` holds one row per distinct firmware state; rows are never updated or deleted, so the history stays.
`environment_config.fw_id` links every experiment to its state, and the firmware hash is part of `env_hash`, so a firmware change creates a new environment row.
`hardware_config.fw_id` points to the machine's current state.
When a new state appears on a host, A-LEMS logs a warning that lists the changed fields (for example `ec_version: 2.75.3 -> 3.5.8`).

**Provenance.** MEASURED, confidence 0.95: the values are what the firmware reports about itself; they are not checked against the vendor's release files.

## Using it

Firmware of the current machine and its history:

```sql
SELECT fw_id, first_seen_utc_ns, bios_version, soc_firmware_version, ec_version, pd_firmware_version
FROM firmware_config ORDER BY fw_id;
```

Firmware per experiment:

```sql
SELECT e.exp_id, f.ec_version, f.soc_firmware_version
FROM experiments e
JOIN environment_config c ON c.env_id = e.env_id
LEFT JOIN firmware_config f ON f.fw_id = c.fw_id;
```

Rule for analysis: never pool runs from different `fw_id` without a firmware term or a stated check that the firmware did not change the result.

On GB10, the type 45 fields need one sudo rule (read only, this exact command): run `sudo bash scripts/fix_permissions.sh` once.
