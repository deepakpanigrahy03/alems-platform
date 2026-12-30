# Changelog

Releases are tagged on `main`. Earlier history is in the git log.

## v2026.12.30

Thermal accounting
- HeatSpan pinned to 1.2.1: trace stamped at the cell end, start at or before dispatch, coverage by clipping.
- Thermal trace origin on a whole UTC second, so HeatSpan's 1 s cells are whole UTC seconds and independent of when
  recording started.
- GB10 old firmware exposure baseline 49.8 C (25th percentile of idle readings, n 400); the earlier calibration
  median 49.3 C is kept as a cross check. New firmware 43.6 C, unchanged. Firmware is assigned by session start
  time against one UTC bound.
- Session laws are checked once per session. The handover allowance is read from HeatSpan's gap parameter.
  Interference means a compute process other than the system under test on the GPU. New law: desktop graphics
  using more than the configured GPU memory.

Power telemetry
- Power limits are read from `power*_cap`, with hardware ceilings from `power*_max`, into the new table
  `run_power_caps`. The live power on each limit channel (`power*_input`) goes to `run_power_channel_readings`.
- `run_power_limits` is no longer written. Until this release it held the live channel reading, not the limit;
  its rows are kept as recorded. Earlier runs have no recorded caps and are never filled with later values.
- Schema migration v153 (two new tables, DDL only).

Scoring
- Code tasks: the first complete block that defines the asked function, in rescoring and code execution alike.
- Numeric answers: boxed value, then an answer line (bold marks and line breaks allowed), then "N ... in total" in
  the last paragraph, then the last number.
- Short answer questions: only the stated answer is scored (after the last "Final Answer", else the first line).
- Manual verdict corrections are never overwritten by a rescore.
