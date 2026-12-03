"""
extensions/thermal_exposure/analysis: offline thermal analysis.

Runs outside the platform's run path. Reads a consistent snapshot of a
recording store (never the store itself) and writes only to a separate
analysis store.

  store       snapshot of a recording store; the analysis store and its tables
  series      one time line per channel and sensor (per-run tables + between-runs tables)
  fit         step-response fits (one and two terms, constant step or measured power trace)
  calibration hold qualification, fits, linearity, repeatability, held-out check
  exposure    energy above idle and temperature-accelerated exposure terms, bootstrap
  historical  run-level reanalysis of old stores (relative to run start, never above idle)
  report      Markdown summary for gate G3

Every name of a channel or sensor comes from the machine profile and the
analysis config, so the same code serves every platform the recorder supports.
"""

ANALYSIS_VERSION = "1.0.0"
