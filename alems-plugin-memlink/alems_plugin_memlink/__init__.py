"""
alems_plugin_memlink: traffic readers recorded on every run, every platform.

Author: Deepak Panigrahy
Date: 2026-12-13
Version: 1.0.0

Two readers in the alems.readers.traffic family:
  cpu_mem       CPU memory read and write bytes (memory controller PMU, else core PMU)
  cpu_gpu_link  CPU to GPU link bytes (PCIe via NVML; C2C reported with its reason)
Each result carries table_family, so core persistence writes it to its own tables.
"""

__version__ = "1.0.0"
