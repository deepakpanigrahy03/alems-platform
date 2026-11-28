"""
Energy foundation fixes 1 to 3: rail idle power, goal GPU total, goal GPU share of package.
Answers worked out by hand. Author: Deepak Panigrahy. Date: 2026-11-28. Version: 1.0.0
"""
import sqlite3
from types import SimpleNamespace as NS

from core.readers.measurement_schema import ENERGY_COUNTER, POWER_RAIL
from core.utils import idle_baseline as ib
from core.attribution.legacy_v1 import goal_execution_etl as ge


class _Reader(object):
    """Counter pkg grows 30 W; rail dc reads a constant 40000 mW (40 W)."""
    def __init__(self, domains):
        self._d = domains
        self._t0 = ib.time.time()

    def get_measurement_schema(self):
        return NS(domains=self._d)

    def read_energy(self):
        out = {}
        for d in self._d:
            if d.domain_type == ENERGY_COUNTER:
                out[d.native_key] = int((ib.time.time() - self._t0) * 30 * 1_000_000)
            else:
                out[d.native_key] = 40000
        return out


def _dom(key, kind):
    return NS(native_key=key, canonical_name=key.upper(), domain_type=kind)


def test_rail_keys_follow_the_schema_on_any_platform():
    counters_only = _Reader([_dom("package-0", ENERGY_COUNTER), _dom("dram", ENERGY_COUNTER)])   # x86 style
    rails_only = _Reader([_dom("cpu", POWER_RAIL), _dom("gpu", POWER_RAIL)])                    # power only style
    mixed = _Reader([_dom("pkg", ENERGY_COUNTER), _dom("dc_input", POWER_RAIL)])                # GB10 style
    assert ib._power_rail_keys(counters_only) == set()
    assert ib._power_rail_keys(rails_only) == {"cpu", "gpu"}
    assert ib._power_rail_keys(mixed) == {"dc_input"}


def test_rail_power_is_the_mean_reading_not_a_difference():
    r = _Reader([_dom("pkg", ENERGY_COUNTER), _dom("dc_input", POWER_RAIL)])
    sums, counts = ib._rail_mean_mw(r, {"dc_input"}, 0.35, poll_s=0.1)
    assert counts["dc_input"] >= 3
    assert sums["dc_input"] / counts["dc_input"] / 1000.0 == 40.0      # 40 W, never ~0


def test_no_rails_still_waits_and_reads_nothing():
    r = _Reader([_dom("pkg", ENERGY_COUNTER)])
    t = ib.time.time()
    sums, counts = ib._rail_mean_mw(r, set(), 0.2, poll_s=0.05)
    assert sums == {} and counts == {} and ib.time.time() - t >= 0.19


def test_goal_gpu_total_is_gross_and_share_uses_package():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE runs (run_id INTEGER, gpu_total_energy_uj INTEGER, pkg_energy_uj INTEGER)")
    c.execute("INSERT INTO runs VALUES (2, 441685000, 921907000)")      # goal 2 real values
    attempts = [(1, 2, 1, 87388000, 331902000)]                         # attempt row: dynamic GPU 331.9 J
    assert ge._run_column(c, attempts, "gpu_total_energy_uj") == [441685000]
    assert ge._run_column(c, attempts, "pkg_energy_uj") == [921907000]
    assert ge._run_column(c, [(1, None, 1, 0, 0)], "pkg_energy_uj") == [None]
    c.execute("INSERT INTO runs VALUES (3, 100, 200)")
    two_runs = [(1, 2, 0, 0, 0), (2, 3, 1, 0, 0)]                       # retry in its own run
    one_run = [(1, 2, 0, 0, 0), (2, 2, 1, 0, 0)]                        # retry inside the same run
    assert ge._run_column(c, two_runs, "pkg_energy_uj") == [921907000, 200]
    assert ge._run_column(c, one_run, "pkg_energy_uj") == [921907000]
