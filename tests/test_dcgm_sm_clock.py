"""DCGM backend returns the SM clock (field 100); a blank value stays absent."""
import core.readers.gpu_collector as gc


class _FV(object):
    def __init__(self, value, blank=False):
        self.value, self.isBlank = value, blank


class _Entry(object):
    def __init__(self, fv):
        self.values = [fv]


class _Coll(object):
    def __init__(self, fields):
        self.values = {0: {k: _Entry(v) for k, v in fields.items()}}


def _backend(fields):
    b = gc.DCGMBackend.__new__(gc.DCGMBackend)
    b._get_latest = lambda: _Coll(fields)
    return b


def test_sm_clock_from_dcgm():
    b = _backend({gc.DCGMBackend.FIELD_GPU_UTIL: _FV(40.0), gc.DCGMBackend.FIELD_GPU_TEMP: _FV(61),
                  gc.DCGMBackend.FIELD_SM_CLOCK: _FV(2411)})
    s = b.read_signals()
    assert s["sm_clock_mhz"] == 2411 and s["temperature_c"] == 61


def test_blank_clock_stays_absent():
    b = _backend({gc.DCGMBackend.FIELD_SM_CLOCK: _FV(0, blank=True)})
    assert "sm_clock_mhz" not in b.read_signals()


def test_clock_field_is_watched():
    assert gc.DCGMBackend.FIELD_SM_CLOCK == 100
