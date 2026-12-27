"""Grammar coverage: where a syntax grammar may report an error (README "Grammar coverage"; design:
docs/design/2026-12-13-grammar-coverage-diagnostics-and-identifier-roles.md). Generated from the grammars, the examples
and the scope classification; nothing here is curated."""

from __future__ import annotations

from .specs import Specs, in_range, parse_version
from .syntax import grammar_versions, load_grammar

LOOSE = ("expression", "tokens", "token")


def loose_rules(grammar, start: str) -> list[str]:
    """Rules reachable from start (in a grammar already filtered to one version) that refer to a loose built-in
    themselves. The excluded part of `A - B` does not count: it only narrows A."""
    seen = {start}
    hits: set[str] = set()

    def walk(node, rule):
        kind = node[0]
        if kind == "ref":
            name = node[1]
            if name in LOOSE:
                hits.add(rule)
            elif name in grammar.rules and name not in seen:
                seen.add(name)
                walk(grammar.rules[name], name)
        elif kind in ("seq", "alt"):
            for child in node[1]:
                walk(child, rule)
        elif kind in ("opt", "star", "plus"):
            walk(node[1], rule)
        elif kind == "ver":
            walk(node[2], rule)
        elif kind == "minus":
            walk(node[1], rule)

    walk(grammar.rules[start], start)
    return sorted(hits)


def _next(version: str) -> str:
    parts = version.split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    return ".".join(parts)


def open_items(specs: Specs, syn_id: str, engine: str) -> list[str]:
    """Reasons of the scope rules with status open that name this syntax spec: forms the grammar lacks."""
    ref = f"syntax:{syn_id}"
    out = []
    for doc in specs.docs.get("scope", {}).values():
        if doc.get("engine") != engine:
            continue
        for rule in doc["rules"]:
            if rule["status"] == "open" and ref in rule.get("specs", []):
                out.append(rule["reason"])
    return out


def coverage(specs: Specs, syn_id: str, engine: str) -> list[dict]:
    """[{since, until, level, loose?}] over the engine's described versions (oldest series to the one after the
    newest). level: complete (no loose built-in reachable, no strict gap, no open scope item for the spec),
    partial (loose built-ins reachable from the rules in `loose`; an error is only sure on a path through none of
    them), incomplete (forms missing or a strict gap: the grammar may reject valid SQL, so no error is sure)."""
    syn = specs.get("syntax", syn_id)
    entry = syn["grammars"][engine]
    series = sorted((v["series"] for v in specs.get("engine", engine)["versions"]), key=parse_version)
    first = max(series[0], entry.get("since", "0"), key=parse_version)
    end = _next(series[-1])
    stricts = [ex["engines"][engine] for ex in syn["examples"]
               if ex.get("gap") == "strict" and engine in ex["engines"]]
    points = {first}
    points |= grammar_versions(specs, syn_id, engine)
    points |= set(series)
    for rng in stricts:
        points |= {rng[k] for k in ("since", "until") if k in rng}
    points = sorted((p for p in points if parse_version(first) <= parse_version(p) < parse_version(end)),
                    key=parse_version)
    grammar = load_grammar(specs, syn_id, engine)
    blocked = bool(open_items(specs, syn_id, engine))
    out: list[dict] = []
    for i, point in enumerate(points):
        until = points[i + 1] if i + 1 < len(points) else end
        if blocked or any(in_range(point, rng) for rng in stricts):
            item = {"level": "incomplete"}
        else:
            loose = loose_rules(grammar.for_version(point), entry["start"])
            item = {"level": "partial", "loose": loose} if loose else {"level": "complete"}
        if out and {k: v for k, v in out[-1].items() if k not in ("since", "until")} == item:
            out[-1]["until"] = until
        else:
            out.append({"since": point, "until": until, **item})
    return out


def coverage_for(specs: Specs, syn_id: str, engine: str, version: str) -> dict:
    """The coverage entry for one version: absent before the grammar's since, incomplete after the newest described
    series (nothing is claimed for versions without a test target)."""
    since = specs.get("syntax", syn_id)["grammars"][engine].get("since", "0")
    if parse_version(version) < parse_version(since):
        return {"level": "absent"}
    for item in coverage(specs, syn_id, engine):
        if in_range(version, item):
            return item
    return {"level": "incomplete"}
