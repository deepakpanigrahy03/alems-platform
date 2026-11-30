"""Tool stub: without a stub, web_search and api_query record a failure, never a success."""
from core.execution.tools import real_tools as rt


def test_web_search_without_stub_is_a_failure(monkeypatch):
    monkeypatch.setattr(rt, "_stub_base", lambda: None)
    assert rt.WebSearchTool().execute("energy").success is False


def test_api_query_without_stub_is_a_failure(monkeypatch):
    monkeypatch.setattr(rt, "_stub_base", lambda: None)
    assert rt.APIQueryTool().execute("/metrics").success is False
