"""Session recorder during goal runs: samples kept with their read time, nothing written during a run."""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_experiment_recorder import _rec, _zones, store  # noqa: E402,F401  (store is a fixture)


def _count(store, table="te_thermal_samples"):
    return store.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]


def test_three_goal_windows_are_covered_at_the_full_rate(store):
    """Scaled version of the box test (3 goals of 20+ s): 3 runs of 0.5 s at 50 Hz, no gap over two intervals."""
    rec = _rec(store)
    rec.open()
    windows = []
    for _ in range(3):
        time.sleep(0.2)
        rec.pause()
        a = rec._ts()
        n = _count(store)
        time.sleep(0.5)
        assert _count(store) == n, "written during a run"
        b = rec._ts()
        rec.resume()
        windows.append((a, b))
    time.sleep(0.2)
    rec.close()
    ts = sorted(r[0] for r in store.execute("SELECT timestamp_ns FROM te_thermal_samples WHERE zone_id = 1"))
    for a, b in windows:
        inside = [t for t in ts if a <= t <= b]
        assert len(inside) >= 15, "goal window not covered"
        assert max(y - x for x, y in zip(inside, inside[1:])) < 3 * 20_000_000


def test_subprocess_reader_stays_paused(store):
    calls = {"n": 0}

    def smi():
        calls["n"] += 1
        return _zones()
    smi.uses_subprocess = True
    rec = _rec(store, readers={"THERMAL_ZONE": smi})
    rec.open()
    time.sleep(0.2)
    rec.pause()
    time.sleep(0.1)
    n = calls["n"]
    time.sleep(0.4)
    assert calls["n"] == n, "a subprocess reader ran during a run"
    rec.resume()
    time.sleep(0.2)
    assert calls["n"] > n
    rec.close()


def test_pause_waits_for_a_write_in_progress(store):
    rec = _rec(store)
    rec.open()
    time.sleep(0.1)

    def slow_write():
        with rec._write_gate:
            time.sleep(0.3)
    t = threading.Thread(target=slow_write)
    t.start()
    time.sleep(0.05)
    t0 = time.monotonic()
    rec.pause()
    assert time.monotonic() - t0 >= 0.2, "pause() did not wait for the write to finish"
    t.join()
    rec.resume()
    rec.close()


def test_buffer_cap_writes_and_counts_instead_of_dropping(store):
    rec = _rec(store)
    rec.max_buffer_rows = 20
    rec.open()
    time.sleep(0.2)
    rec.pause()
    n = _count(store)
    time.sleep(0.8)
    assert rec._cap_flushes >= 1, "cap reached but not counted"
    assert _count(store) > n, "cap reached but samples not written"
    rec.resume()
    rec.close()
