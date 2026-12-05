"""
Test: a planned tool that is not offered never gets an LLM stand-in (fabricated tool output).

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

import inspect

from core.execution import agentic


def test_unoffered_tool_is_recorded_not_simulated():
    src = inspect.getsource(agentic.AgenticExecutor.execute)
    i = src.index("tool_not_offered")
    assert i < src.index("# LLM execution")       # the guard runs before the LLM stand in
