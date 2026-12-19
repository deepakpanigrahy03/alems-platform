"""tests/test_b19_unknown_energy.py: B19, unknown workload energy never crashes a repetition."""
import unittest

from core.models.derived_energy_measurement import DerivedEnergyMeasurement
from core.sustainability.calculator import SustainabilityCalculator


def _derived(workload_uj, package_uj=5_000_000):
    d = DerivedEnergyMeasurement.__new__(DerivedEnergyMeasurement)  # no constructor args needed
    object.__setattr__(d, "workload_energy_uj", workload_uj)
    object.__setattr__(d, "package_energy_uj", package_uj)
    return d


class TestB19(unittest.TestCase):
    def test_none_stays_none(self):
        self.assertIsNone(_derived(None).workload_energy_j)
        self.assertIsNone(_derived(None, None).package_energy_j)

    def test_value_converts(self):
        self.assertAlmostEqual(_derived(2_500_000).workload_energy_j, 2.5)

    def test_receipt_skipped(self):
        # returns before touching any calculator state, so no instance is needed
        self.assertIsNone(SustainabilityCalculator.calculate_from_derived(None, _derived(None)))


if __name__ == "__main__":
    unittest.main()
