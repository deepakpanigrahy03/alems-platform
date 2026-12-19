"""tests/test_b19_stats.py: B19, unknown energies are left out of statistics, never counted as 0."""
import math
import unittest

from core.execution.base import calc_stats


class TestB19Stats(unittest.TestCase):
    def test_none_left_out(self):
        s = calc_stats([1.0, None, 3.0])
        self.assertEqual(s["n"], 2)
        self.assertAlmostEqual(s["mean"], 2.0)

    def test_all_unknown(self):
        s = calc_stats([None, None])
        self.assertEqual(s["n"], 0)
        self.assertTrue(math.isnan(s["mean"]))

    def test_empty(self):
        self.assertEqual(calc_stats([])["n"], 0)


if __name__ == "__main__":
    unittest.main()
