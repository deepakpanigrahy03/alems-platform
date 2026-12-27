"""46.28: the question of a goal. Author: Deepak Panigrahy. Run: python3 tests/test_task_question.py"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.execution import task_question as tq  # noqa: E402


class Loader:
    ok = True
    def get_task_prompt(self, dataset, sample_id):
        if not Loader.ok:
            raise OSError("offline, not cached")
        return {"prompt": "What is %s #%d?" % (dataset, sample_id), "expected_answer": "42"}


def main():
    sys.modules["core.execution.benchmark_loader"] = types.SimpleNamespace(BenchmarkLoader=Loader)
    t1 = {"id": "gsm8k_t1_001", "prompt": None, "benchmark": {"dataset": "gsm8k", "sample_id": 7}}
    out = tq.ensure_question(t1)
    assert out["prompt"] == "What is gsm8k #7?" and out["expected_answer"] == "42"
    assert t1["prompt"] is None                                  # caller's dict not changed
    t3 = {"id": "debug_with_file_check", "prompt": "Fix the bug"}
    assert tq.ensure_question(t3) is t3                          # static prompt kept as is
    Loader.ok = False
    try:
        tq.ensure_question(t1)
        raise AssertionError("must refuse")
    except ValueError as e:
        assert "not loaded" in str(e)
    print("test_task_question: ok")


if __name__ == "__main__":
    main()
