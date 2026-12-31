"""Grammar coverage: where a syntax grammar may report an error (README "Grammar coverage"; design:
docs/design/2026-12-13-grammar-coverage-diagnostics-and-identifier-roles.md). Generated from the grammars, the examples,
the scope classification and the tested versions; nothing here is curated."""

from __future__ import annotations

from .specs import Specs, in_range, parse_version
from .syntax import grammar_versions, load_grammar

LOOSE = ("expression", "tokens", "token")
BLOCKING = ("open", "planned", "out-of-scope")  # scope statuses whose `specs` name forms a grammar lacks


def loose_rules(grammar, start: str) -> list[str]:
    """Rules reachable from start (in a grammar already filtered to one version) that refer to a loose built-in
    themselves. Both sides of `A - B` count: a loose A accepts too much, a loose B excludes too much (it may reject
    valid SQL)."""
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
            walk(node[2], rule)

    walk(grammar.rules[start], start)
    return sorted(hits)


def used_specs(specs: Specs, syn_id: str, engine: str) -> list[str]:
    """The spec and every spec its grammar uses, transitively."""
    out, todo = [], [syn_id]
    while todo:
        sid = todo.pop()
        if sid in out:
            continue
        out.append(sid)
        todo += specs.get("syntax", sid)["grammars"][engine].get("uses", [])
    return out


def blocking_rules(specs: Specs, syn_id: str, engine: str) -> list[str]:
    """Reasons of the scope rules (open, planned, out-of-scope) that name this syntax spec: forms the grammar lacks."""
    ref = f"syntax:{syn_id}"
    out = []
    for doc in specs.docs.get("scope", {}).values():
        if doc.get("engine") != engine:
            continue
        for rule in doc["rules"]:
            if rule["status"] in BLOCKING and ref in rule.get("specs", []):
                out.append(rule.get("reason", ""))
    return out


def tested_versions(specs: Specs, engine: str) -> list[str]:
    """Server versions the tests ran on (their generated keyword lists)."""
    return sorted({kw["version"] for kw in specs.docs.get("keywords", {}).values() if kw.get("engine") == engine},
                  key=parse_version)


def _series_of(version: str, series: list[str]) -> str | None:
    """The series a version belongs to: the newest series that starts at or before it (8.2.0 is in series 8.1)."""
    found = None
    for s in series:
        if parse_version(s) <= parse_version(version):
            found = s
    return found


def _end(series: list[str], tested: list[str]) -> str:
    """Where claims stop: after the newest tested version's release at the series' next level (9.7.4 in series 9:
    9.8; 18.7 in series 18: 18.8; 3.53.1 in series 3.53: 3.53.2). Without a tested version in the newest series: its
    start."""
    newest = series[-1]
    inside = [v for v in tested if _series_of(v, series) == newest]
    if not inside:
        return newest
    depth = len(newest.split("."))
    parts = list(parse_version(inside[-1])) + [0] * (depth + 1)
    return ".".join(str(p) for p in parts[:depth] + [parts[depth] + 1])


def coverage(specs: Specs, syn_id: str, engine: str) -> list[dict]:
    """[{since, until, level, loose?}] from the grammar's since to just after the newest tested version (`_end`).
    level: complete (no loose built-in reachable, no strict gap with a valid statement, no scope rule naming the spec or a spec it uses),
    partial (the rules in `loose` reach a loose built-in; an error is only sure on a path through none of them),
    incomplete (forms missing, such a strict gap, or a series without a test target: no error is sure). Versions outside
    every range: no claim (unknown)."""
    syn = specs.get("syntax", syn_id)
    entry = syn["grammars"][engine]
    series = sorted((v["series"] for v in specs.get("engine", engine)["versions"]), key=parse_version)
    tested = tested_versions(specs, engine)
    first = max(series[0], entry.get("since", "0"), key=parse_version)
    end = _end(series, tested)
    if parse_version(end) <= parse_version(first):
        return []
    chain = used_specs(specs, syn_id, engine)
    stricts = [ex["engines"][engine] for sid in chain for ex in specs.get("syntax", sid)["examples"]
               if ex.get("gap") == "strict" and ex["expect"] == "valid" and engine in ex["engines"]]
    untested = {s for s in series if not any(_series_of(v, series) == s for v in tested)}
    points = {first} | set(series)
    for sid in chain:
        points |= grammar_versions(specs, sid, engine)
    for rng in stricts:
        points |= {rng[k] for k in ("since", "until") if k in rng}
    points = sorted((p for p in points if parse_version(first) <= parse_version(p) < parse_version(end)),
                    key=parse_version)
    grammar = load_grammar(specs, syn_id, engine)
    blocked = any(blocking_rules(specs, sid, engine) for sid in chain)
    out: list[dict] = []
    for i, point in enumerate(points):
        until = points[i + 1] if i + 1 < len(points) else end
        if blocked or any(in_range(point, rng) for rng in stricts) or _series_of(point, series) in untested:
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
    """The coverage entry for one version; outside every range {level: unknown} (no claim)."""
    for item in coverage(specs, syn_id, engine):
        if in_range(version, item):
            return item
    return {"level": "unknown"}
