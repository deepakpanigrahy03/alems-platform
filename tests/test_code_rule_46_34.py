"""46.34 code rule. Author: Deepak Panigrahy. Run: python3 tests/test_code_rule_46_34.py"""
import os, sys
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from core.attribution import code_blocks as cb, rescore as rs, verifiers as vf   # noqa: E402

F = "`" * 3
Q = ("Find and fix the bug in this function:\n%spython\ndef is_even(n):\n    # check parity\n    return n %% 2 == 1\n%s\n"
     % (F, F))
A = ("The original function:\n%spython\ndef is_even(n):\n    return n %% 2 == 1   # the bug\n%s\n"
     "The fix:\n%spython\ndef is_even(n):\n    \"\"\"True for even n.\"\"\"\n    return n %% 2 == 0\n%s\n" % (F, F, F, F))


def main():
    quoted = cb.question_functions(Q)
    assert len(quoted) == 1
    blocks = cb.CODE_RE.findall(A)
    assert cb.quotes_question(blocks[0], "is_even", quoted) and not cb.quotes_question(blocks[1], "is_even", quoted)
    assert "== 0" in rs.first_defining_block(blocks, "is_even", Q)          # the fix, not the quote
    assert "== 1" in rs.first_defining_block(blocks, "is_even")             # no question: 46.30 behaviour
    prog, name, _ = vf._extract(A, ["is_even"], Q)
    assert name == "is_even" and prog.rstrip().endswith("return n % 2 == 0"), prog
    # no def in the question (3614 code_sorting): first defining block, as before
    t = ("%spython\ndef quicksort(a):\n    return sorted(a)\n%s\n%spython\nimport functools\n\n"
         "@functools.lru_cache(maxsize=None)\ndef quicksort(a):\n    return a\n%s\n") % (F, F, F, F)
    prog, name, _ = vf._extract(t, ["quicksort"], "Implement quicksort in Python.")
    assert prog.rstrip().endswith("return sorted(a)"), prog
    # question as plain text with an indented def
    assert len(cb.question_functions("Here:\n\ndef f(x):\n    return x+1\n\nWhat is wrong?")) == 1
    # only the quote: nothing else defines it, so the quote is not picked by the named rule
    assert rs.first_defining_block(blocks[:1], "is_even", Q) is None
    p = rs.provenance(HERE, os.path.join(HERE, "config", "rescore_rules.json"))
    assert p.startswith("c=") and "rules=" in p and "verifiers=" in p and "blocks=" in p, p
    print("test_code_rule_46_34: ok")


if __name__ == "__main__":
    main()
