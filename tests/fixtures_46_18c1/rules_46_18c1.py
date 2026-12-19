"""Rule definitions added by 46.18c1 (shared by the patcher and the tests)."""
import random

_rng = random.Random(46181)                      # fixed seed: same hidden list everywhere
_BIG = [_rng.randint(-1000, 1000) for _ in range(200)]
_SORT = [[], [1], [3, 1, 2], [5, 5, 1], [-2, 7, 0, -9], [1, 2, 3, 4], [9, 8, 7], _BIG]
_F = [0, 1]
while len(_F) < 32:
    _F.append(_F[-1] + _F[-2])
_N = list(range(1, 11)) + [20, 30]               # n = 0 left out: undefined in the 1 indexed convention

RULES = {
    "code_sorting": {"type": "code_exec", "entry": ["quicksort", "quick_sort"], "inplace_ok": True,
                     "cases": [[[x], sorted(x)] for x in _SORT]},
    "code_fibonacci": {"type": "code_exec", "entry": ["fibonacci", "fib", "nth_fibonacci"],
                       "cases": [[[n], _F[n]] for n in _N],     # F(0)=0, F(1)=1
                       "alt": [_F[n - 1] for n in _N]},          # 1 indexed: fib(1)=0, fib(2)=1
    "t3_debug_simple": {"type": "code_or_formula", "entry": "overhead_fraction",
                        "cases": [[[10, 10], 0.0], [[10, 5], 0.5], [[10, 0], 1.0]],
                        "formula": "(total - successful) / total"},
    "debug_python_logic": {"type": "code_exec", "entry": "calculate_average",
                           "cases": [[[[1, 2, 3]], 2], [[[5]], 5], [[[-2, 2]], 0], [[[1.5, 2.5]], 2.0],
                                     [[[]], {"any_of": [0, None, {"raises": "ValueError"}]}]],
                           "record": {"empty_list_behaviour": 4}},
    "calibration_steady_decode": {"type": "unknown", "why": "calibration_no_answer"},
}
