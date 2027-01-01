"""Bundle all specs into one JSON file for consumers."""

from __future__ import annotations

import json
from pathlib import Path

from .diagrams import render_all
from .specs import Specs
from .grammar_coverage import coverage as grammar_coverage
from .syntax import grammar_path

FORMAT_VERSION = 16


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
            g["coverage"] = grammar_coverage(specs, doc_id, eid)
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
    from .objects import bundle_section as objects_section
    bundle["objects"] = objects_section(specs)
    bundle["errors"] = {doc["engine"]: doc for doc in specs.docs["errors"].values()}
    from .errorcodes import bundle_section as error_codes_section
    bundle["error_codes"] = error_codes_section(specs)
    bundle["statements"] = {doc["engine"]: doc for doc in specs.docs.get("statements", {}).values()}
    if verification and verification.is_file():
        bundle["verification"] = json.loads(verification.read_text(encoding="utf-8"))

    out.parent.mkdir(parents=True, exist_ok=True)
    render_all(specs, out.parent / "syntax")
    out.write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), default=str) + "\n", encoding="utf-8")
    fixtures = out.parent / "fixtures.json"
    fixtures.write_text(json.dumps(build_fixtures(specs, bundle.get("verification")), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def build_fixtures(specs: Specs, verification: dict | None = None) -> dict:
    """Test corpora for consumers (dist/fixtures.json, next to the bundle and with its format_version): the split
    cases of tests/split with their expected units, each checked on the servers by `dbspecs test --only split`, and
    the highlight cases of tests/highlight with their token classes (`dbspecs test --only highlight`), and the error
    location cases of tests/errors with the errors each target sent (`dbspecs test --only errors`; from the
    verification results, so only after a test run)."""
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
            "options": t.get("options", {}),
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
    return {"format_version": FORMAT_VERSION, "split": split, "highlight": highlight, "completion": completion,
            "diagnostics": _diagnostics_fixtures(specs),
            "errors": _error_fixtures(specs, verification),
            "error_classes": _error_class_fixtures(specs, verification),
            "statements": [{"id": tid, "engines": t["engines"], "cases": [
                {k: c[k] for k in ("sql", "class", "rule", "statements", "engines") if k in c} for c in t["cases"]]}
                for tid, t in sorted(specs.docs.get("statements-test", {}).items())]}


def _diagnostics_fixtures(specs: Specs) -> list[dict]:
    """The cases of tests/diagnostics with the expected range in UTF-8 bytes."""
    from .errors import parse_case, to_bytes

    out = []
    for test_id, t in sorted(specs.docs["diagnostics-test"].items()):
        cases = []
        for c in t["cases"]:
            sql, rng = parse_case(c["sql"])
            cases.append({"sql": sql, **({"start": to_bytes(sql, rng[0]), "end": to_bytes(sql, rng[1])} if rng else {}),
                          **{k: c[k] for k in ("syntax", "settings", "statements", "status", "code", "reason", "severity", "expected", "expected_has",
                                                     "engines")
                             if k in c}})
        out.append({"id": test_id, "engines": t["engines"], "versions": t.get("versions", {}), "cases": cases})
    return out


def _error_class_fixtures(specs: Specs, verification: dict | None) -> list[dict]:
    """Per scenario: the expected class, codes and retry, and the errors each target sent for it (code, message)."""
    sent: dict[tuple[str, str], list[dict]] = {}  # (test id, scenario id) -> errors as sent
    for r in (verification or {}).get("results") or []:
        if r.get("kind") == "error-classes":
            for t in r.get("texts") or []:
                sent.setdefault((r["id"], t["scenario"]), []).append(
                    {"target": r["target"], "version": r.get("version"), "code": t["code"], "message": t["message"],
                     **({"fields": t["fields"]} if t.get("fields") else {})})
    out = []
    for test_id, t in sorted(specs.docs.get("error-classes-test", {}).items()):
        out.append({"id": test_id, "engines": t["engines"], "scenarios": [
            {"id": sc["id"], "class": sc["class"], "codes": sc["code"] if isinstance(sc["code"], list) else [sc["code"]],
             **{k: sc[k] for k in ("retry", "engines") if k in sc}, "sent": sent.get((test_id, sc["id"]), [])}
            for sc in t["scenarios"]]})
    return out


def _error_fixtures(specs: Specs, verification: dict | None) -> list[dict]:
    """Per case: the statement, the expected range (UTF-8 bytes) and rule, and what each target sent for it."""
    from .errors import parse_case, to_bytes

    sent: dict[tuple[str, str], list[dict]] = {}  # (test id, sql) -> errors as sent, with target and version
    for r in (verification or {}).get("results") or []:
        if r.get("kind") == "errors":
            for t in r.get("texts") or []:
                sent.setdefault((r["id"], t["sql"]), []).append(
                    {"target": r["target"], "version": r.get("version"), **{k: v for k, v in t.items() if k != "sql"}})
    out = []
    for test_id, t in sorted(specs.docs["errors-test"].items()):
        cases = []
        for case in t["cases"]:
            sql, rng = parse_case(case["sql"])
            cases.append({
                "sql": sql,
                "range": None if rng is None else {"start": to_bytes(sql, rng[0]), "end": to_bytes(sql, rng[1])},
                **{k: case[k] for k in ("code", "rule", "engines") if k in case},
                "sent": sent.get((test_id, sql), []),
            })
        out.append({"id": test_id, "description": t.get("description"), "engines": t["engines"],
                    "versions": t.get("versions", {}), "cases": cases})
    return out
