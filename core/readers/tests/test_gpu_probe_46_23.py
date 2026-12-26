"""46.23 vendor neutral GPU telemetry probe."""
from core.readers.gpu_probe import probe


class _B:
    SOURCE = "fake"

    def __init__(self, available=True, values=()):
        self._available = available
        self._values = list(values)

    def is_available(self):
        return self._available

    def read_energy_uj(self, gpu_index=0):
        return self._values.pop(0) if self._values else None


def test_real_reading_is_energy():
    r = probe(_B(values=[None, 1234]), timeout_s=2, poll_s=0.01, diagnosers={})
    assert r.energy_ok and r.value == 1234


def test_connected_without_energy_is_not_supported():
    r = probe(_B(values=[]), timeout_s=0.05, poll_s=0.01, diagnosers={})
    assert r.available and not r.energy_ok
    assert "no energy reading" in r.reason


def test_unavailable_backend():
    r = probe(_B(available=False), timeout_s=0.05, poll_s=0.01, diagnosers={})
    assert not r.available and not r.energy_ok


def test_vendor_diagnoser_gives_reason_and_fix():
    r = probe(_B(values=[]), timeout_s=0.05, poll_s=0.01,
              diagnosers={"fake": lambda: ("GPU requires reset", "reboot the machine")})
    assert r.reason == "GPU requires reset" and r.fix == "reboot the machine"


def test_reader_exception_never_raises():
    class Bad(_B):
        def read_energy_uj(self, gpu_index=0):
            raise RuntimeError("boom")
    r = probe(Bad(), timeout_s=0.05, poll_s=0.01, diagnosers={})
    assert not r.energy_ok
