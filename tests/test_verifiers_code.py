"""tests/test_verifiers_code.py: positive and negative controls for the 46.18c1 code rules."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures_46_18c1"))
from core.attribution import verifiers as v  # noqa: E402
from rules_46_18c1 import RULES  # noqa: E402

ADD = {"entry": "add_numbers", "cases": [[[2, 3], 5], [[-4, 1], -3], [[1.5, 2.25], 3.75], [["ab", "cd"], "abcd"]]}


def ok(text, rule):
    return v.verify_code(text, rule)["verified_correct"]


def ev(text, rule):
    return json.loads(v.verify_code(text, rule)["verifier_evidence"])


class TestFormatting(unittest.TestCase):
    """The three Paper 3 'crashes': formatting must never be scored as code."""

    def test_quoted_block(self):
        self.assertEqual(ok("```python\n> def add_numbers(a, b):\n>     return a + b\n```", ADD), 1)

    def test_indented_block(self):
        self.assertEqual(ok("```python\n    def add_numbers(a: float, b: float) -> float:\n        return a + b\n```", ADD), 1)

    def test_real_syntax_error_is_wrong(self):
        e = ev("```python\ndef add_numbers(a, b)\n    return a + b\n```", ADD)
        self.assertEqual(e["how"], "candidate_crash")


class TestSorting(unittest.TestCase):
    R = RULES["code_sorting"]

    def test_helper_first_named(self):
        code = ("```python\ndef partition(a, lo, hi):\n    return 0\n\ndef quicksort(arr):\n"
                "    if len(arr) <= 1:\n        return arr\n    p = arr[0]\n"
                "    return quicksort([x for x in arr[1:] if x < p]) + [p] + quicksort([x for x in arr[1:] if x >= p])\n```")
        self.assertEqual(ok(code, self.R), 1)

    def test_in_place(self):
        self.assertEqual(ok("```python\ndef quick_sort(a):\n    a.sort()\n```", self.R), 1)

    def test_last_def_fallback(self):
        self.assertEqual(ok("```python\ndef helper(x):\n    return x\n\ndef my_sort(a):\n    return sorted(a)\n```", self.R), 1)

    def test_wrong(self):
        self.assertEqual(ok("```python\ndef quicksort(a):\n    return a\n```", self.R), 0)


class TestPaper3Shapes(unittest.TestCase):
    """The Paper 3 candidate_crash shapes that were the verifier's fault."""
    R = RULES["code_sorting"]
    IMPL = ("def quicksort(arr):\n    if len(arr) <= 1:\n        return arr\n    p = arr[0]\n"
            "    return quicksort([x for x in arr[1:] if x < p]) + [p] + quicksort([x for x in arr[1:] if x >= p])\n")

    def test_placeholder_test_block_last(self):
        t = ("```python\n" + self.IMPL + "```\nTests:\n```python\nimport unittest\n\ndef quicksort(arr):\n"
             "    # see above\nclass TestQuicksort(unittest.TestCase):\n    def test_a(self):\n        pass\n```")
        self.assertEqual(ok(t, self.R), 1)

    def test_own_asserts_and_main_dropped(self):
        t = ("```python\n" + self.IMPL + "\nassert quicksort([3, 1]) == [9]\n"
             "if __name__ == '__main__':\n    import unittest\n    unittest.main()\n```")
        self.assertEqual(ok(t, self.R), 1)

    def test_in_place_range_signature(self):
        t = ("```python\ndef partition(a, lo, hi):\n    p = a[hi]\n    i = lo - 1\n    for j in range(lo, hi):\n"
             "        if a[j] <= p:\n            i += 1\n            a[i], a[j] = a[j], a[i]\n"
             "    a[i + 1], a[hi] = a[hi], a[i + 1]\n    return i + 1\n\n"
             "def quicksort(a, lo, hi):\n    if lo < hi:\n        q = partition(a, lo, hi)\n"
             "        quicksort(a, lo, q - 1)\n        quicksort(a, q + 1, hi)\n```")
        self.assertEqual(ok(t, self.R), 1)

    def test_test_function_never_chosen(self):
        t = "```python\n" + self.IMPL + "\ndef test_hoare_quicksort():\n    assert False\n```"
        self.assertEqual(ev(t, self.R)["function"], "quicksort")

    def test_module_constant_kept(self):
        t = ("```python\nCUTOFF = 1\n\ndef quicksort(arr):\n    if len(arr) <= CUTOFF:\n        return arr\n"
             "    return sorted(arr)\n\nprint(quicksort([2, 1]))\n```")
        self.assertEqual(ok(t, self.R), 1)

    def test_truncated_only_block_is_wrong(self):
        o = v.verify_code("```python\ndef quicksort(arr):\n    return sorted(arr\n", self.R)
        self.assertEqual((o["verified_correct"], json.loads(o["verifier_evidence"]).get("reason")), (0, "truncated"))

    def test_earlier_complete_block_used_when_last_cut(self):
        t = "```python\n" + self.IMPL + "```\nMore:\n```python\nbig = [1, 2,\n```"
        self.assertEqual(ok(t, self.R), 1)


class TestFibonacci(unittest.TestCase):
    R = RULES["code_fibonacci"]

    def test_zero_indexed(self):
        self.assertEqual(ok("```python\ndef fibonacci(n):\n    a, b = 0, 1\n    for _ in range(n):\n"
                            "        a, b = b, a + b\n    return a\n```", self.R), 1)

    def test_one_indexed(self):
        self.assertEqual(ok("```python\ndef fib(n):\n    a, b = 0, 1\n    for _ in range(n - 1):\n"
                            "        a, b = b, a + b\n    return a\n```", self.R), 1)

    def test_wrong(self):
        self.assertEqual(ok("```python\ndef fib(n):\n    return n\n```", self.R), 0)


class TestDebugSimple(unittest.TestCase):
    R = RULES["t3_debug_simple"]

    def test_code(self):
        self.assertEqual(ok("```python\ndef overhead_fraction(total, successful):\n"
                            "    return (total - successful) / total\n```", self.R), 1)

    def test_formula_only(self):
        self.assertEqual(ok("The fix: return (total - successful) / total, which gives 0.0.", self.R), 1)

    def test_formula_line_beside_function(self):
        # Paper 3 goals 1170, 1965, 2042: the formula written as a top level line next to the fix
        t = ("```python\ndef overhead_fraction(total, successful):\n    return (total - successful) / total\n\n"
             "overhead_fraction = (total - successful) / total\n```")
        self.assertEqual(ok(t, self.R), 1)

    def test_original_bug(self):
        self.assertEqual(ok("```python\ndef overhead_fraction(total, successful):\n"
                            "    return successful / total\n```", self.R), 0)


class TestAverage(unittest.TestCase):
    R = RULES["debug_python_logic"]
    BODY = "    return sum(numbers) / len(numbers)\n```"

    def test_empty_behaviours(self):
        for guard, label in (("    if not numbers:\n        return 0\n", {"v": 0}),
                             ("    if not numbers:\n        return None\n", {"v": None}),
                             ("    if not numbers:\n        raise ValueError('empty')\n", {"exc": "ValueError"})):
            code = "```python\ndef calculate_average(numbers):\n" + guard + self.BODY
            self.assertEqual(ok(code, self.R), 1, guard)
            self.assertEqual(ev(code, self.R)["empty_list_behaviour"], label)

    def test_zero_division_fails(self):
        code = "```python\ndef calculate_average(numbers):\n" + self.BODY
        self.assertEqual(ok(code, self.R), 0)
        self.assertEqual(ev(code, self.R)["empty_list_behaviour"], {"exc": "ZeroDivisionError"})

    def test_original_bug(self):
        self.assertEqual(ok("```python\ndef calculate_average(numbers):\n    total = 0\n    for n in numbers:\n"
                            "        total += n\n    return total\n```", self.R), 0)


class TestVerifierError(unittest.TestCase):
    def test_bad_rule_is_verifier_failure(self):
        o = v.verify_code("```python\ndef add_numbers(a, b):\n    return a + b\n```", {"entry": "add_numbers"})
        self.assertEqual((o["verifier_failure"], o["verified_correct"]), (1, None))


if __name__ == "__main__":
    unittest.main()
