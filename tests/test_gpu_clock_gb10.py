"""SM clock is kept when the memory clock is not supported (GB10)."""
import core.readers.gpu_collector as gc


class _NotSupported(Exception):
    pass


class _FakeNvml(object):
    NVML_CLOCK_SM = 0
    NVML_CLOCK_MEM = 1
    NVML_TEMPERATURE_GPU = 0

    def __init__(self, mem_supported):
        self.mem_supported = mem_supported

    def nvmlDeviceGetClockInfo(self, handle, kind):
        if kind == self.NVML_CLOCK_MEM and not self.mem_supported:
            raise _NotSupported("Not Supported")
        return 2411 if kind == self.NVML_CLOCK_SM else 4266

    def nvmlDeviceGetUtilizationRates(self, handle):
        raise _NotSupported("not needed")

    def nvmlDeviceGetMemoryInfo(self, handle):
        raise _NotSupported("not needed")

    def nvmlDeviceGetTemperature(self, handle, kind):
        return 60


def _reader(mem_supported):
    cls = next(c for c in vars(gc).values()
               if isinstance(c, type) and "read_signals" in vars(c))
    obj = cls.__new__(cls)
    obj._handle = object()
    obj._pynvml = _FakeNvml(mem_supported)
    return obj


def test_sm_clock_kept_when_mem_clock_unsupported():
    s = _reader(mem_supported=False).read_signals()
    assert s["sm_clock_mhz"] == 2411
    assert "mem_clock_mhz" not in s


def test_both_clocks_when_supported():
    s = _reader(mem_supported=True).read_signals()
    assert (s["sm_clock_mhz"], s["mem_clock_mhz"]) == (2411, 4266)
