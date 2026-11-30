-- =============================================================================
-- migrations/schema/v136_energy_domain_roles_and_ticks.sql
-- DDL only (MSC-4). Immutable after first commit (MSC-1). Reserved in RESERVED.md (MSC-7).
-- Matching columns in core/database/schema.py (SC-2) and _col_additions (MSC-5).
--
-- energy_domains.split_role: which part of the package a meter measures.
--   cpu     CPU cores; attributed energy splits the sum of these meters (v4)
--   gpu     GPU; reported from its own meter, never split by CPU ticks
--   memory  memory subsystem
--   other   a measured part that is none of the above
--   view    a second view of energy already measured by another meter; never summed
--   NULL    a root (package, unified) or not yet classified
-- Values are seeded by migrations/seed/s025_energy_domain_roles.sql.
--
-- interrupt_samples: machine irq and softirq ticks (same /proc/stat read as user and
-- system), task process stime (same /proc/[pid]/stat read as proc_ticks), and the
-- serving engine cgroup cpu.stat usage_usec (NULL until the server has its own cgroup).
-- =============================================================================

ALTER TABLE energy_domains ADD COLUMN split_role TEXT
    CHECK (split_role IS NULL OR split_role IN ('cpu', 'gpu', 'memory', 'other', 'view'));

ALTER TABLE interrupt_samples ADD COLUMN irq_ticks_start INTEGER;
ALTER TABLE interrupt_samples ADD COLUMN irq_ticks_end INTEGER;
ALTER TABLE interrupt_samples ADD COLUMN softirq_ticks_start INTEGER;
ALTER TABLE interrupt_samples ADD COLUMN softirq_ticks_end INTEGER;
ALTER TABLE interrupt_samples ADD COLUMN proc_stime_start INTEGER;
ALTER TABLE interrupt_samples ADD COLUMN proc_stime_end INTEGER;
ALTER TABLE interrupt_samples ADD COLUMN server_usage_usec_start INTEGER;
ALTER TABLE interrupt_samples ADD COLUMN server_usage_usec_end INTEGER;
