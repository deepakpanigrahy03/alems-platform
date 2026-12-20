"""46.21: every methodology reference is a dict with a title, read the way seed_methodology reads it
(one yaml.safe_load per file; a list, or the file's references key)."""
from pathlib import Path

import yaml

REFS = Path(__file__).resolve().parents[3] / "config" / "methodology_refs"
# Known multi document file (not a seeded method id); any other multi document file fails the test.
KNOWN_MULTI_DOC = {"hardware_telemetry.yaml"}


def test_every_reference_is_a_dict_with_title():
    bad = []
    for f in sorted(REFS.glob("*.yaml")):
        if f.name in KNOWN_MULTI_DOC:
            continue
        try:
            data = yaml.safe_load(f.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            bad.append("%s: not one yaml document (%s)" % (f.name, type(exc).__name__))
            continue
        refs = data if isinstance(data, list) else (data or {}).get("references", [])
        for i, r in enumerate(refs or []):
            if not isinstance(r, dict) or not r.get("title"):
                bad.append("%s[%d]: %r" % (f.name, i, r))
    assert not bad, "references must be dicts with a title: %s" % bad
