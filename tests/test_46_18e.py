"""tests/test_46_18e.py: B4 LLM span end rule; B5 prochot unknown; v146 seed shapes."""
import unittest

from core.vocabularies.agent.span_builder import _llm_end


class TestLlmEnd(unittest.TestCase):
    def test_order(self):
        self.assertEqual(_llm_end({"request_start_ns": 10, "last_token_time_ns": 99})[1:], ("observed", "last_token_time_ns"))
        self.assertEqual(_llm_end({"request_start_ns": 0, "api_latency_ms": 2.0}), (2_000_000, "derived", "api_latency_ms"))

    def test_zero_latency_is_missing(self):
        # BFCL rows: api_latency_ms 0.0, real duration in total_time_ms
        self.assertEqual(_llm_end({"request_start_ns": 0, "api_latency_ms": 0.0, "total_time_ms": 1500.0}),
                         (1_500_000_000, "derived", "total_time_ms"))

    def test_never_open_when_start_known(self):
        self.assertEqual(_llm_end({"request_start_ns": 5}), (5, "unknown", "no_end_recorded"))

    def test_no_start(self):
        self.assertEqual(_llm_end({})[0], None)


class TestProchot(unittest.TestCase):
    def test_default_unknown(self):
        import dataclasses
        from core.models import energy_measurement as em
        seen = 0
        for obj in vars(em).values():
            if dataclasses.is_dataclass(obj) and isinstance(obj, type):
                for f in dataclasses.fields(obj):
                    if f.name == "prochot_events":
                        seen += 1
                        self.assertIsNone(f.default)
        self.assertGreater(seen, 0)


if __name__ == "__main__":
    unittest.main()
