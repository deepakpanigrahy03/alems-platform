"""
core/attribution/code_blocks.py: functions quoted from the question (46.34).

Author: Deepak Panigrahy

A debugging task shows a faulty function; answers often quote it before giving the fix. A code block whose
asked function equals a function of the question is that quote, not the answer. Functions are compared as
parsed code: comments, spacing and the docstring do not count; decorators, signature and body do.
"""
import ast
import copy
import re
import textwrap

CODE_RE = re.compile(r"```(?:python|py)?[ \t]*\n(.*?)```", re.S)


def func_dump(fn):
    """Structure of one function without its docstring."""
    n = copy.deepcopy(fn)
    b = n.body
    if b and isinstance(b[0], ast.Expr) and isinstance(getattr(b[0], "value", None), ast.Constant) \
            and isinstance(b[0].value.value, str):
        n.body = b[1:] or [ast.Pass()]
    return ast.dump(n)


def _def_snippets(text):
    """Code blocks of the text, else each 'def' at a line start with its indented lines."""
    blocks = CODE_RE.findall(text or "")
    if blocks:
        return blocks
    out, lines = [], (text or "").splitlines()
    for i, ln in enumerate(lines):
        if re.match(r"\s*def\s+\w+\s*\(", ln):
            ind = len(ln) - len(ln.lstrip())
            body = [ln]
            for nxt in lines[i + 1:]:
                if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= ind:
                    break
                body.append(nxt)
            out.append("\n".join(body))
    return out


def question_functions(question):
    """Structures of every function shown in the question."""
    found = set()
    for b in _def_snippets(question):
        try:
            tree = ast.parse(textwrap.dedent(b))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.add(func_dump(n))
    return found


def quotes_question(code, name, quoted):
    """True when the top level function `name` of code equals a function of the question."""
    if not quoted:
        return False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name and func_dump(n) in quoted
               for n in tree.body)
