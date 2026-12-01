-- s026_energy_domain_meanings.sql: plain meaning of every energy domain (shown by `alems show energy`).
-- Each line: what the meter measures, on which platforms it exists, and whether it is summed or only a view.
-- Seed: idempotent UPDATEs by name; a domain not in the catalog is untouched.
-- Author: Deepak Panigrahy. Date: 2026-11-30.

UPDATE energy_domains SET description = 'Whole processor package energy: on GB10 the SoC package (CPU, GPU, memory controller, fabric) from SPBM; on x86 the RAPL package counter' WHERE name = 'PACKAGE';
UPDATE energy_domains SET description = 'x86 RAPL PP0: energy of the CPU cores only (inside the package)' WHERE name = 'CORE';
UPDATE energy_domains SET description = 'x86 RAPL PP1 / uncore: integrated GPU on client Intel, uncore elsewhere (inside the package)' WHERE name = 'UNCORE';
UPDATE energy_domains SET description = 'x86 RAPL DRAM: memory energy on server CPUs; measured outside the package counter' WHERE name = 'DRAM';
UPDATE energy_domains SET description = 'GB10 Grace performance cores (Cortex X925 clusters), SPBM counter; split by CPU time' WHERE name = 'CPU_P';
UPDATE energy_domains SET description = 'GB10 Grace efficiency cores (Cortex A725 clusters), SPBM counter; split by CPU time' WHERE name = 'CPU_E';
UPDATE energy_domains SET description = 'GPU energy from the SoC monitor (GB10 SPBM): the GPU meter that is summed into the package parts' WHERE name = 'GPU';
UPDATE energy_domains SET description = 'AMD EPYC core complex die 0: energy of the cores on that die' WHERE name = 'CCD0';
UPDATE energy_domains SET description = 'AMD EPYC core complex die 1: energy of the cores on that die' WHERE name = 'CCD1';
UPDATE energy_domains SET description = 'AMD EPYC I/O die: memory controllers, Infinity Fabric and I/O' WHERE name = 'IODIE';
UPDATE energy_domains SET description = 'Apple silicon: whole SoC energy (CPU, GPU, Neural Engine, memory) from IOReport' WHERE name = 'UNIFIED';
UPDATE energy_domains SET description = 'Apple silicon CPU clusters energy (IOReport)' WHERE name = 'CPU_APPLE';
UPDATE energy_domains SET description = 'Apple silicon GPU energy (IOReport)' WHERE name = 'GPU_APPLE';
UPDATE energy_domains SET description = 'Group: energy of interconnects and network links (no meter of its own)' WHERE name = 'NETWORK';
UPDATE energy_domains SET description = 'NVLink chip to chip link between Grace CPU and the GPU (GB10, Grace Hopper); no direct meter yet' WHERE name = 'NVLINK_C2C';
UPDATE energy_domains SET description = 'NVLink between GPUs (multi GPU servers)' WHERE name = 'NVLINK';
UPDATE energy_domains SET description = 'RDMA network adapter energy' WHERE name = 'RDMA';
UPDATE energy_domains SET description = 'InfiniBand adapter energy' WHERE name = 'INFINIBAND';
UPDATE energy_domains SET description = 'Group: fixed function accelerators (no meter of its own)' WHERE name = 'ACCELERATOR';
UPDATE energy_domains SET description = 'Deep Learning Accelerator: NVIDIA fixed function inference engine; on GB10 an SPBM channel, about 0.1 W idle; view, not summed' WHERE name = 'DLA';
UPDATE energy_domains SET description = 'Neural processing unit (e.g. Apple Neural Engine)' WHERE name = 'NPU';
UPDATE energy_domains SET description = 'Group: storage devices (no meter of its own)' WHERE name = 'STORAGE';
UPDATE energy_domains SET description = 'NVMe drive energy' WHERE name = 'NVME';
UPDATE energy_domains SET description = 'GPU energy from NVML/DCGM (driver counter): a second view of the GPU, compared with the SPBM GPU, never summed' WHERE name = 'GPU_DCGM';
UPDATE energy_domains SET description = 'GB10 SPBM SoC package power rail (sampled power, integrated): a view of the package, never summed' WHERE name = 'SOC_PKG';
UPDATE energy_domains SET description = 'GB10 SPBM rail feeding CPU and GPU together (sampled power): a view, never summed' WHERE name = 'CPU_GPU';
UPDATE energy_domains SET description = 'GB10 SPBM core voltage rail (sampled power): a view, never summed' WHERE name = 'VCORE';
UPDATE energy_domains SET description = 'Power entering the board from the external adapter (sampled): whole machine including conversion losses; a view, never summed' WHERE name = 'DC_INPUT';
UPDATE energy_domains SET description = 'GB10 SPBM pre regulator rail (sampled power, before the voltage regulators): a view, never summed' WHERE name = 'PREREG';
