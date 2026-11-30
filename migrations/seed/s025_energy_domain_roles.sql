-- s025_energy_domain_roles.sql
-- split_role for every catalog domain (column added by v136).
-- Runs on every machine via alems dev migrate --run.
-- Data only (MSC-4/MSC-6). Idempotent: rerun sets the same values. Reserved in RESERVED.md (MSC-7).
--
-- Why: attributed energy splits CPU dynamic energy by CPU tick share. On NVIDIA Grace GB10
-- the PACKAGE meter includes the GPU (GPU is its child), so splitting the package by CPU
-- ticks gave the task a share of GPU energy. The role says which meters are CPU.
--
-- UNCORE is 'other': on client Intel parts the RAPL uncore zone is the integrated GPU,
-- on server parts it is the system agent; the x86 audit decides. GPU_DCGM measures the
-- same GPU as GPU on GB10, and the SPBM rails are not additive with the counters: 'view'.
-- Roots (PACKAGE, UNIFIED, NETWORK, ACCELERATOR, STORAGE) keep NULL.

UPDATE energy_domains SET split_role = 'cpu'
WHERE name IN ('CORE', 'CPU_P', 'CPU_E', 'CCD0', 'CCD1', 'CPU_APPLE');

UPDATE energy_domains SET split_role = 'gpu'
WHERE name IN ('GPU', 'GPU_APPLE');

UPDATE energy_domains SET split_role = 'memory'
WHERE name IN ('DRAM');

UPDATE energy_domains SET split_role = 'other'
WHERE name IN ('UNCORE', 'IODIE', 'NPU');

UPDATE energy_domains SET split_role = 'view'
WHERE name IN ('GPU_DCGM', 'DLA', 'SOC_PKG', 'CPU_GPU', 'VCORE', 'DC_INPUT', 'PREREG');
