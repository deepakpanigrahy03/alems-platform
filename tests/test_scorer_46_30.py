"""46.30 scorer fix, cases taken from the p3t1 block answers. Author: Deepak Panigrahy.
Run: python3 tests/test_scorer_46_30.py"""
import importlib.util, os, sys
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location("ax", os.path.join(HERE, "core", "execution", "scorers", "answer_extract.py"))
ax = importlib.util.module_from_spec(spec); spec.loader.exec_module(ax)
from core.attribution import rescore as rs        # noqa: E402
from core.attribution import verifiers as vf      # noqa: E402

F = "`" * 3


def num(t):
    return ax.extract_final_number(t)[:2]


def main():
    # A. numbers
    assert num("Total bolts\n= 2 + 1\n= 3 bolts\n\nSo, the robe requires 3 bolts in total (2 blue and 1 white).") == (3.0, "total_phrase")
    assert num("It takes 3 bolts in total to make the robe, with 2 bolts of blue fiber and 1 bolt of white fiber.") == (3.0, "total_phrase")
    assert num("### Final Answer:\n\n**3 bolts** of fiber in total.\n\nThis includes 2 bolts of blue fiber and 1 bolt of white fiber.")[0] == 3.0
    assert num("$$\n\\boxed{3}\n$$\n\nIt takes **3 bolts in total** - 2 bolts of blue and 1 bolt of white.") == (3.0, "boxed")
    assert num("$$\n\\boxed{\\$70,000}\n$$\n\nprofit of $70,000.\n\nmultiply original by 2.5 -> $200,000.") == (70000.0, "boxed")
    assert num("work...\n#### 18") == (18.0, "gsm8k_marker")
    assert num("The answer is 7 apples, from 3 + 4.") == (7.0, "answer_phrase")
    assert num("She has 12 apples.\n\nShe gives away 5, leaving 7.") == (7.0, "last_number")
    assert num("He spent 130,000 in total.\n\nHis profit is 70,000.") == (70000.0, "last_number")   # earlier paragraph ignored
    # B. first defining block
    blocks = ["def f(x):\n    return x + 1\n", ">>> f(1)\n2\n", "def f_fast(x):\n    return x + 1\n"]
    assert rs.first_defining_block(blocks, "f") == blocks[0]
    assert rs.first_defining_block(["def f(:\n", "def f(x):\n    return 2\n"], "f") == "def f(x):\n    return 2\n"
    assert rs.first_defining_block(["print(1)\n"], "f") is None
    row = {"prompt": "from typing import List\n", "entry_point": "add1",
           "test": "def check(c):\n    assert c(1) == 2\n"}
    text = ("Here:\n%spython\ndef add1(x):\n    return x + 1\n%s\nUse:\n%spython\n>>> add1(1)\n2\n%s\n" % (F, F, F, F))
    assert rs.score_unit_tests(text, row) == (1, "tests_pass")
    # C. verifiers: 3614 main quicksort, later lru_cache variant
    t = ("%spython\ndef quicksort(arr):\n    if len(arr) <= 1:\n        return arr\n    p = arr[0]\n"
         "    return quicksort([x for x in arr[1:] if x < p]) + [p] + quicksort([x for x in arr[1:] if x >= p])\n%s\n"
         "%spython\narr = [3, 1]\nprint(quicksort(arr))\n%s\n"
         "%spython\nimport functools\n\n@functools.lru_cache(maxsize=None)\ndef quicksort(arr):\n    return arr\n%s\n") % (F, F, F, F, F, F)
    prog, name, _ = vf._extract(t, ["quicksort", "quick_sort"])
    assert name == "quicksort" and prog.rstrip().endswith("[p] + quicksort([x for x in arr[1:] if x >= p])"), prog
    # D. stated answer
    s3964 = ("The musical is **Whistle Down the Wind**.\n\n### Important Clarification:\nNot *Sunset Boulevard*.\n\n"
             "### Final Answer:\n**Whistle Down the Wind** premiered on that date.")
    s3998 = "It is *The Phantom of the Opera*.\n- *Sunset Boulevard* is not it.\n\n**Final Answer: The Phantom of the Opera** ✅"
    s4066 = "**Final Answer:**\n\nThe man behind The Chipmunks was **Ross Bagdasarian Sr.**\n\nHis son Ross Bagdasarian Jr."
    s3971 = "The man behind The Chipmunks was **Ross Bagdasarian Sr.**, an American musician.\n\n### Full Name:\nDavid Seville"
    r2 = {"type": "contains_any", "answer_scope": "stated", "expected": ["Sunset Boulevard", "Sunset Blvd"]}
    r1 = {"type": "contains_any", "answer_scope": "stated", "expected": ["David Seville", "Ross Bagdasarian"]}
    assert rs._score_contains(ax, "contains_any", r2, s3964)[0] == 0
    assert rs._score_contains(ax, "contains_any", r2, s3998)[0] == 0
    assert rs._score_contains(ax, "contains_any", r2, "The musical is **Sunset Boulevard**.\nIt opened in 1993.")[0] == 1
    assert rs._score_contains(ax, "contains_any", r1, s4066)[0] == 1
    assert rs._score_contains(ax, "contains_any", r1, s3971)[0] == 1
    assert rs._score_contains(ax, "contains_any", dict(r2, answer_scope=None), s3964)[0] == 1   # old rule: any mention
    print("test_scorer_46_30: ok")


if __name__ == "__main__":
    main()
