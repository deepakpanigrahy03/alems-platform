"""
Test: llama-server b13017 metrics (read 2026-12-05 11:17): KV fields NULL, never 0; hit rate and queues read.

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

from alems_plugin_llama_cpp import adapter as ad

METRICS = """llamacpp:prompt_tokens_total 1379
llamacpp:prompt_tokens_cached_total 1210
llamacpp:prompt_seconds_total 0.328307
llamacpp:tokens_predicted_total 32
llamacpp:n_decode_total 32
llamacpp:requests_processing 0
llamacpp:requests_deferred 0
llamacpp:n_busy_slots_per_decode 1
"""


def _adapter(metrics):
    a = ad.LlamaCppAdapter.__new__(ad.LlamaCppAdapter)    # no network probing
    a._fetch_metrics = lambda: metrics
    a._endpoint, a._probe_timeout = None, 1.0
    return a


def test_b13017_cache_state_null_not_zero_and_hit_rate():
    c = _adapter(ad._parse_prometheus(METRICS)).get_cache_state()
    assert c.capacity_tokens is None and c.occupancy_fraction is None and c.occupied_tokens is None
    assert abs(c.hit_rate_aggregate - 1210 / 1379) < 1e-6


def test_b13017_queue_state():
    q = _adapter(ad._parse_prometheus(METRICS)).get_queue_state()
    assert q.active == 0 and q.waiting == 0


def test_no_metrics_no_slots_gives_empty_state():
    q = _adapter({}).get_queue_state()
    assert q.active in (None, 0)
