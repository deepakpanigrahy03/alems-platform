"""
Boundary reads: every cumulative counter at before, t0, t1, after; rails skipped.
Author: Deepak Panigrahy. Date: 2026-11-29. Version: 1.0.0
"""
from core.execution.run_persistence import boundary_read_rows, _counter_domains

# GB10 like catalog: package and GPU counters cumulative; DC_INPUT rail is not cumulative,
# so it is absent from the cumulative list passed in.
CATALOG = [(1, "package-0,pkg"), (7, "gpu"), (24, "gpu_dcgm"), (2, "core,cpu"), (12, "cpu")]


def _ml(**extra):
    ml = {"rapl_before_pretask": {"pkg": 100, "gpu": 10, "dc_input": 5000},
          "rapl_at_t0": {"pkg": 200, "gpu": 20, "dc_input": 5100},
          "rapl_at_t1": {"pkg": 500, "gpu": 70, "dc_input": 5200},
          "rapl_after_task": {"pkg": 560, "gpu": 75, "dc_input": 5300},
          "start_time_ns": 1, "task_start_ns": 2, "task_end_ns": 3, "end_time_ns": 4}
    ml.update(extra)
    return ml


def test_counters_at_four_marks_rails_skipped():
    rows = boundary_read_rows(9, _ml(), CATALOG)
    keys = {(r[1], r[3]) for r in rows}
    assert keys == {(m, k) for m in ("before", "t0", "t1", "after") for k in ("pkg", "gpu")}
    t = {(r[1], r[3]): r[5] for r in rows}
    assert t[("t1", "pkg")] - t[("t0", "pkg")] == 300      # task energy from its own reads
    assert {r[6] for r in rows if r[1] == "t1"} == {3}


def test_gpu_counter_rows_and_domain():
    rows = boundary_read_rows(9, _ml(boundary_gpu_uj={"t0": 7, "t1": 9}), CATALOG)
    g = [r for r in rows if r[2] == "gpu_counter"]
    assert [(r[1], r[4], r[5]) for r in g] == [("t0", 24, 7), ("t1", 24, 9)]


def test_ambiguous_key_keeps_no_domain():
    assert _counter_domains(CATALOG)["cpu"] is None and _counter_domains(CATALOG)["pkg"] == 1


def test_missing_reads_write_nothing():
    assert boundary_read_rows(9, {}, CATALOG) == []
