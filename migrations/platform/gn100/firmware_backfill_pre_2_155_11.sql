-- GN100 only (migrations/platform/gn100, MSC-3). B11: runs before the Dec 15 2026 firmware update
-- (Acer package 2.155.11, EC 3.5.8, PD 5.22) recorded no firmware. The earlier versions were never
-- captured, so the row says so instead of guessing; backfilled = 1 marks it.
INSERT OR IGNORE INTO firmware_config (firmware_hash, hostname, platform_class, soc_firmware_version,
    ec_version, pd_firmware_version, method_id, backfilled)
VALUES ('gn100-pre-2.155.11-unrecorded', 'gn100-2b96', 'nvidia_grace', 'before 2.155.11 (not recorded)',
    NULL, NULL, 'backfill_by_date_v1', 1);
UPDATE environment_config
   SET fw_id = (SELECT fw_id FROM firmware_config WHERE firmware_hash = 'gn100-pre-2.155.11-unrecorded')
 WHERE fw_id IS NULL AND kernel_version LIKE '%-nvidia' AND created_at < '2026-12-15 14:45:00';
