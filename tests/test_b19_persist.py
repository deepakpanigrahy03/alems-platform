"""tests/test_b19_persist.py: B19, a run with unknown energy is stored with NULL energy, never 0."""
import unittest

from core.database.repositories.runs import RunsRepository


class TestB19Persist(unittest.TestCase):
    def setUp(self):
        self.repo = RunsRepository.__new__(RunsRepository)  # extraction needs no store

    def test_unknown_energy(self):
        f = self.repo._extract_from_ml_features({"duration_sec": 2.0, "instructions": 10, "cycles": 5,
                                                 "total_tokens": 4})
        for k in ("total_energy_j", "total_energy_uj", "avg_power_watts"):
            self.assertIsNone(f[k], k)

    def test_known_energy(self):
        f = self.repo._extract_from_ml_features({"energy_j": 3.0, "duration_sec": 2.0})
        self.assertEqual(f["total_energy_uj"], 3_000_000)
        self.assertAlmostEqual(f["avg_power_watts"], 1.5)


if __name__ == "__main__":
    unittest.main()
