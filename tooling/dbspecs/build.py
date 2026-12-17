"""Bundle all specs into one JSON file for consumers."""

from __future__ import annotations

import json
from pathlib import Path

from .diagrams import render_all
from .specs import Specs
from .syntax import grammar_path

FORMAT_VERSION = 3


def build(specs: Specs, out: Path, verification: Path | None = None) -> Path:
    queries = {}
    for doc_id, q in specs.docs["query"].items():
        q = json.loads(json.dumps(q))  # deep copy
        base = specs.path("query", doc_id).parent
        for var in q["variants"]:
            var["sql"] = (base / var["file"]).read_text(encoding="utf-8")
        queries[doc_id] = q

    syntax = {}
    for doc_id, syn in specs.docs["syntax"].items():
        syn = json.loads(json.dumps(syn))
        for eid, g in syn["grammars"].items():
            g["ebnf"] = grammar_path(specs, doc_id, eid).read_text(encoding="utf-8")
        syntax[doc_id] = syn

    bundle = {
        "format_version": FORMAT_VERSION,
        "engines": specs.docs["engine"],
        "protocols": specs.docs["protocol"],
        "lexical": specs.docs["lexical"],
        "capabilities": specs.docs["capability"],
        "operations": specs.docs["operation"],
        "queries": queries,
        "syntax": syntax,
        "keywords": {kw["engine"]: {} for kw in specs.docs["keywords"].values()},
    }
    for kw in specs.docs["keywords"].values():
        bundle["keywords"][kw["engine"]][kw["version"]] = kw
    from .types import bundle_section
    bundle["types"] = bundle_section(specs)
    bundle["context"] = specs.docs["context"]
    from .functions import bundle_section as functions_section
    bundle["functions"] = functions_section(specs)
    if verification and verification.is_file():
        bundle["verification"] = json.loads(verification.read_text(encoding="utf-8"))

    out.parent.mkdir(parents=True, exist_ok=True)
    render_all(specs, out.parent / "syntax")
    out.write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), default=str) + "\n", encoding="utf-8")
    fixtures = out.parent / "fixtures.json"
    fixtures.write_text(json.dumps(build_fixtures(specs), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def build_fixtures(specs: Specs) -> dict:
    """Test corpora for consumers (dist/fixtures.json, next to the bundle and with its format_version): the split
    cases of tests/split with their expected units, each checked on the servers by `dbspecs test --only split`, and
    the highlight cases of tests/highlight with their token classes (`dbspecs test --only highlight`)."""
    split = []
    for test_id, t in sorted(specs.docs["split"].items()):
        units = []
        for u in t["units"]:
            u = {"text": u} if isinstance(u, str) else dict(u)
            u.setdefault("complete", True)
            units.append(u)
        split.append({
            "id": test_id,
            "description": t.get("description"),
            "engines": t["engines"],
            "versions": t.get("versions", {}),
            "settings": {e: s.get("settings", {}) for e, s in t.get("session", {}).items() if s.get("settings")},
            "script": t["script"],
            "units": units,
        })
    highlight = []
    for test_id, t in sorted(specs.docs["highlight"].items()):
        highlight.append({
            "id": test_id,
            "description": t.get("description"),
            "engines": t["engines"],
            "versions": t.get("versions", {}),
            "settings": {e: s.get("settings", {}) for e, s in t.get("session", {}).items() if s.get("settings")},
            "script": t["script"],
            "tokens": [{"text": x[0], "class": x[1]} if isinstance(x, list) else x for x in t["tokens"]],
        })
    completion = [{"id": test_id, "description": t.get("description"), "engines": t["engines"],
                   "versions": t.get("versions", {}), "cases": t["cases"]}
                  for test_id, t in sorted(specs.docs["completion"].items())]
    return {"format_version": FORMAT_VERSION, "split": split, "highlight": highlight, "completion": completion}
