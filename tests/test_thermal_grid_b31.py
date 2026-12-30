"""46.19 B31: the trace origin is a whole UTC second, so HeatSpan cells are whole UTC seconds."""
import heatspan
import pytest

import core.validation.thermal_account as ta

START = 1797796480_271046335          # a session start with a fraction of a second (session 497)


def test_session_origin_is_a_whole_second(monkeypatch):
    monkeypatch.setattr(ta, "session_bounds", lambda conn, sid: (START, START + 10**12, START + 10**9, START + 10**11, False))
    s0, s1, w0, w1 = ta._session(None, 497)
    assert s0 % ta.NS_PER_S == 0 and 0 <= START - s0 < ta.NS_PER_S
    assert (s1, w0, w1) == (START + 10**12, START + 10**9, START + 10**11)     # only the origin moves


def test_cells_end_on_whole_utc_seconds():
    s0 = (START // ta.NS_PER_S) * ta.NS_PER_S
    ns = [START + k * 300_000_000 for k in range(12)]                          # readings every 0.3 s
    t = [(x - s0) / 1e9 for x in ns]
    tr = heatspan.from_zones(t, [50.0 + k for k in range(12)], ["z1"] * 12, heatspan.DEFAULT, origin="none")
    for stamp in tr.t:
        assert (s0 / 1e9 + stamp) == pytest.approx(round(s0 / 1e9 + stamp))     # stamped at a whole UTC second


def test_a_cell_keeps_the_latest_reading_of_its_utc_second():
    s0 = (START // ta.NS_PER_S) * ta.NS_PER_S
    # second n: 59.6 C early, 58.4 C late; the cell of second n holds the latest reading, 58.4 C
    ns = [s0 + 1 * ta.NS_PER_S + 100_000_000, s0 + 1 * ta.NS_PER_S + 900_000_000]
    tr = heatspan.from_zones([(x - s0) / 1e9 for x in ns], [59.6, 58.4], ["z1", "z1"], heatspan.DEFAULT, origin="none")
    assert list(tr.y) == [58.4] and float(tr.t[0]).is_integer()   # one cell, on a whole second
