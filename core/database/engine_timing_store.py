"""
core/database/engine_timing_store.py: the writes of the engine timing collector (SPEC 46.17).

Kept in the database package so every run linked write sits in a writer module (persistence lint).
Both functions take the sanctioned writer (anything with execute(sql, params)); they never open a connection.
"""

from typing import Any, Dict, List


def update_interaction(writer, interaction_id: int, fields: Dict[str, Any]) -> None:
    """Set the given engine timing columns of one llm_interactions row."""
    if not fields:
        return
    cols = list(fields)
    writer.execute("UPDATE llm_interactions SET %s WHERE interaction_id = ?" % ", ".join("%s = ?" % c for c in cols),
                   tuple(fields[c] for c in cols) + (interaction_id,))


def replace_phase_spans(writer, interaction_id: int, run_id: int, request_id: str, phases: List[Dict[str, Any]],
                        source: str, version: str) -> None:
    """Replace the engine_phase_spans rows of one call; a rerun never duplicates."""
    writer.execute("DELETE FROM engine_phase_spans WHERE interaction_id = ?", (interaction_id,))
    for p in phases:
        writer.execute(
            "INSERT INTO engine_phase_spans (interaction_id, run_id, engine_request_id, phase, "
            "start_ns, end_ns, active_compute_ns, source, timing_version) VALUES (?,?,?,?,?,?,?,?,?)",
            (interaction_id, run_id, request_id, p["phase"], p["start_ns"], p["end_ns"],
             p["active_compute_ns"], source, version))
