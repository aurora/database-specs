"""Boundary targets (`role: boundary` in tests/targets.yaml): point releases that pin a version boundary.

A full-suite target (the GA and the newest release of a series, the `X.Y` latest tags) runs everything. A boundary
target runs only what it can tell apart from its neighbours: the specs that name a version inside the interval
(previous target, next target] of the same engine series, plus the generated-list checks and the protocol /
identification checks. `dbspecs test --full` runs the whole suite on it anyway (README, "Testing").

Relevance is decided from the files behind a result: every `since` / `until` in their YAML (version ranges, expect
ranges of syntax examples, by_version, setup entries) and every EBNF `@since` / `@until`, for any engine: it may select
a spec too many, never one too few.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from .specs import ROOT, Specs, load_yaml

# results a boundary target always runs: generated lists and server-level checks, cheap and version-exact
ALWAYS = ("keywords", "types", "functions", "objects", "inventory", "error-codes", "protocol", "connect", "ident", "name-roles")

# result kind -> spec kind (Specs.docs) whose documents produce those results, one result id per document id
SPEC_KINDS = {
    "probe": "capability",
    "test": "test",
    "syntax": "syntax",
    "split": "split",
    "highlight": "highlight",
    "completion": "completion",
    "diagnostics": "diagnostics-test",
    "errors": "errors-test",
    "error-classes": "error-classes-test",
    "statements": "statements-test",
}

ANNOTATION = re.compile(r"@(?:since|until)[ \t]+([0-9]+(?:\.[0-9]+)*)")
INF = 1 << 30


def tag_version(target: dict) -> tuple[int, ...] | None:
    """The version in a target's image tag: (10, 3, 13) for mariadb:10.3.13, (10, 3, INF) for the latest tag
    mariadb:10.3 (newer than every point release of the series); None without a numeric tag."""
    image = target.get("image") or ""
    m = re.search(r":([0-9]+)\.([0-9]+)(?:\.([0-9]+))?$", image)
    if not m:
        return None
    return (int(m[1]), int(m[2]), int(m[3]) if m[3] is not None else INF)


def _key(text: str) -> tuple[int, int, int]:
    parts = [int(p) for p in re.findall(r"[0-9]+", text)[:3]] + [0, 0, 0]
    return (parts[0], parts[1], parts[2])


def interval(target: dict, targets: list[dict]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(previous, next) target versions of the same engine series around a boundary target; a missing neighbour
    is the start / end of the series. A version v is relevant when previous < v <= next."""
    own = tag_version(target)
    series = own[:2]
    peers = sorted(v for t in targets if t["engine"] == target["engine"] and t["id"] != target["id"]
                   and (v := tag_version(t)) is not None and v[:2] == series)
    lower = max((v for v in peers if v < own), default=(*series, -1))
    upper = min((v for v in peers if v > own), default=(*series, INF))
    return lower, upper


def fmt(v: tuple[int, ...]) -> str:
    if v[2] == INF:
        return f"{v[0]}.{v[1]}.x"
    if v[2] < 0:
        return f"{v[0]}.{v[1]}"
    return ".".join(map(str, v))


@lru_cache(maxsize=None)
def _versions(path: Path) -> tuple[str, ...]:
    """Versions a file declares a boundary at: values of `since` / `until` at any depth of a YAML document (version
    ranges, by_version entries, setup entries), `@since` / `@until` annotations of a grammar. Prose (notes such as
    "observed 11.4.13") does not count: it names where something was seen, not where it changes."""
    if not path.is_file():
        return ()
    if path.suffix == ".ebnf":
        return tuple(ANNOTATION.findall(path.read_text(encoding="utf-8")))
    if path.suffix != ".yaml":
        return ()
    out = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("since", "until") and isinstance(value, (str, int, float)):
                    out.append(str(value))
                else:
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(load_yaml(path))
    return tuple(out)


def _files_of_dir(path: Path) -> list[Path]:
    return sorted(p for p in path.parent.iterdir() if p.is_file())


def _refs(node, out: set) -> set:
    """(key, value) of every query / operation / capability a document names, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("query", "operation", "capability") and isinstance(value, str):
                out.add((key, value))
            else:
                _refs(value, out)
    elif isinstance(node, list):
        for value in node:
            _refs(value, out)
    return out


def spec_files(specs: Specs, kind: str, doc_id: str, engine: str) -> list[Path]:
    """The files whose content decides the results of one spec document on an engine."""
    doc_kind = SPEC_KINDS[kind]
    path = specs.path(doc_kind, doc_id)
    files = _files_of_dir(path) if doc_kind == "syntax" else [path]  # syntax.yaml + every grammar of the spec
    if doc_kind == "syntax":  # the grammars it uses (recursively) decide its results too
        seen, todo = {doc_id}, list(specs.get("syntax", doc_id)["grammars"].get(engine, {}).get("uses", []))
        while todo:
            used = todo.pop()
            if used in seen or ("syntax", used) not in specs.paths:
                continue
            seen.add(used)
            files += _files_of_dir(specs.path("syntax", used))
            todo += specs.get("syntax", used)["grammars"].get(engine, {}).get("uses", [])
    if kind == "test":
        for ref_kind, ref_id in _refs(specs.get(doc_kind, doc_id), set()):
            spec_kind = "capability" if ref_kind == "capability" else ref_kind
            if (spec_kind, ref_id) in specs.paths:
                p = specs.path(spec_kind, ref_id)
                files += _files_of_dir(p) if spec_kind == "query" else [p]  # query.yaml + its SQL variants
    if kind in ("split", "highlight", "completion", "diagnostics"):
        files += [ROOT / "lexical" / f"{engine}.yaml", ROOT / "context" / f"{engine}.yaml"]
    if kind == "diagnostics":
        files.append(ROOT / "statements" / f"{engine}.yaml")
        for spec in {c["syntax"] for c in specs.get(doc_kind, doc_id)["cases"] if "syntax" in c}:
            files.append(specs.path("syntax", spec).parent / f"{engine}.ebnf")
    if kind in ("errors", "error-classes"):
        files.append(ROOT / "errors" / f"{engine}.yaml")
    if kind == "statements":
        files.append(ROOT / "statements" / f"{engine}.yaml")
    return files


def relevant(specs: Specs, kind: str, doc_id: str, engine: str, lower, upper) -> bool:
    return any(lower < _key(v) <= upper for path in spec_files(specs, kind, doc_id, engine) for v in _versions(path))


def selection(specs: Specs, target: dict, targets: list[dict] | None = None) -> tuple[list[str], str]:
    """--only patterns for a boundary target (spec-level `kind:id`, plus the ALWAYS kinds) and a one-line summary."""
    if targets is None:
        targets = load_yaml(ROOT / "tests" / "targets.yaml")["targets"]
    lower, upper = interval(target, targets)
    patterns = list(ALWAYS)
    for kind, doc_kind in SPEC_KINDS.items():
        for doc_id, doc in specs.docs[doc_kind].items():
            engines = doc.get("engines") if isinstance(doc, dict) else None
            if engines is not None and target["engine"] not in engines:
                continue
            if relevant(specs, kind, doc_id, target["engine"], lower, upper):
                patterns.append(f"{kind}:{doc_id}")
    specs_n = len(patterns) - len(ALWAYS)
    return patterns, f"boundary target: {specs_n} spec(s) with a version in ({fmt(lower)}, {fmt(upper)}] + generated lists"


def check_targets(targets: list[dict]) -> list[str]:
    """tests/targets.yaml: `role` values, and every boundary target has a numeric point-release tag and a full-suite
    target in its series."""
    errors = []
    for t in targets:
        role = t.get("role")
        if role in (None, "connect"):
            continue
        if role != "boundary":
            errors.append(f"tests/targets.yaml: {t['id']}: unknown role {role!r} (boundary or connect)")
            continue
        v = tag_version(t)
        if v is None or v[2] == INF:
            errors.append(f"tests/targets.yaml: {t['id']}: a boundary target needs an image tag X.Y.Z")
            continue
        if not any(t2.get("role") != "boundary" and t2["engine"] == t["engine"]
                   and (v2 := tag_version(t2)) is not None and v2[:2] == v[:2] for t2 in targets):
            errors.append(f"tests/targets.yaml: {t['id']}: no full-suite target (GA or latest) in series "
                          f"{v[0]}.{v[1]}; a boundary target only runs what differs from its neighbours")
    return errors
