"""
Test: compliance of v140 and the methods added on 2026-12-05 (schema, seeds, docs).

Author: Deepak Panigrahy
Date: 2026-12-05
Version: 1.0.0
"""

from pathlib import Path

from core.database import schema

ROOT = Path(__file__).resolve().parents[1]
IDS = ("dcgm_power_fb_v1", "gpu_process_mem_v1", "llm_engine_timings_v1", "rescore_v1",
       "success_assessment_v1")


def test_schema_matches_v140():
    assert "gpu_process_samples" in schema.CREATE_GPU_PROCESS_SAMPLES
    for col in ("prompt_cached_tokens", "engine_timings_json"):
        assert col in schema.CREATE_LLM_INTERACTIONS


def test_methods_have_seed_ref_and_doc():
    seed = (ROOT / "scripts" / "seed_methodology.py").read_text()
    docs = (ROOT / "config" / "methodology_docs.yaml").read_text()
    for m in IDS:
        assert '"%s"' % m in seed and ("%s:" % m) in docs
        assert (ROOT / "config" / "methodology_refs" / ("%s.yaml" % m)).is_file()
