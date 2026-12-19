"""core/database/annotation_store.py: span_annotations writer for the runner path (WCC-2, SPEC 46.18c2c)."""

import json
from typing import Any, Dict, List


def insert_annotations(conn, annotations: List[Dict[str, Any]]) -> int:
    """Same columns as SQLiteAdapter.insert_span_annotations. Returns rows written."""
    for a in annotations:
        p = a["payload"]
        conn.execute("INSERT INTO span_annotations (span_id, annotation_type, annotation_version, source, payload, "
                     "provenance_ref) VALUES (?,?,?,?,?,?)",
                     (a["span_id"], a["annotation_type"], a.get("annotation_version", "1"), a["source"],
                      p if isinstance(p, str) else json.dumps(p), a.get("provenance_ref")))
    conn.commit()
    return len(annotations)
