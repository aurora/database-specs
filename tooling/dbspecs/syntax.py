"""Statement syntax specs: grammar loading and example checks."""

from __future__ import annotations

from functools import lru_cache

from .ebnf import Grammar, GrammarError, matches, parse_grammar, tokenize
from .specs import Specs, in_range, parse_version, quote_literal, render


def grammar_path(specs: Specs, syn_id: str, engine: str):
    syn = specs.get("syntax", syn_id)
    return specs.path("syntax", syn_id).parent / syn["grammars"][engine]["file"]


_cache: dict = {}


def _parsed(path, case_sensitive: bool) -> Grammar:
    key = (str(path), path.stat().st_mtime, case_sensitive)
    if key not in _cache:
        _cache[key] = parse_grammar(path.read_text(encoding="utf-8"), case_sensitive)
    return _cache[key]


def own_grammar(specs: Specs, syn_id: str, engine: str) -> Grammar:
    """The rules of the grammar file alone, without the grammars it uses."""
    case_sensitive = bool(specs.get("syntax", syn_id)["grammars"][engine].get("case_sensitive_keywords"))
    return _parsed(grammar_path(specs, syn_id, engine), case_sensitive)


def load_grammar(specs: Specs, syn_id: str, engine: str, _seen: tuple = ()) -> Grammar:
    """The grammar with the rules of the grammars it uses (entry `uses`, same engine, recursively). A rule defined in
    both must be identical, unless the entry lists it in `overrides` (this grammar's definition replaces the used
    one, also where the used grammar refers to it); `imported` names where every taken rule comes from."""
    if syn_id in _seen:
        raise GrammarError(f"grammar uses itself: {' -> '.join(_seen + (syn_id,))}")
    own = own_grammar(specs, syn_id, engine)
    uses = specs.get("syntax", syn_id)["grammars"][engine].get("uses", [])
    if not uses:
        return own
    parts = (id(own),) + tuple(id(load_grammar(specs, u, engine, _seen + (syn_id,)))
                               for u in uses if engine in specs.docs["syntax"].get(u, {}).get("grammars", {}))
    hit = _merged.get((syn_id, engine))
    if hit and hit[0] == parts:
        return hit[1]
    rules, imported = dict(own.rules), {}
    overrides = set(specs.get("syntax", syn_id)["grammars"][engine].get("overrides", []))
    for used in uses:
        syn = specs.docs["syntax"].get(used)
        if syn is None or engine not in syn["grammars"]:
            raise GrammarError(f"uses '{used}', which has no {engine} grammar")
        sub = load_grammar(specs, used, engine, _seen + (syn_id,))
        for name, node in sub.rules.items():
            if name in rules:
                if rules[name] != node and name not in overrides:
                    raise GrammarError(f"rule '{name}' is defined differently here and in {used} "
                                       f"(list it in the entry's overrides if this grammar replaces it)")
                continue
            rules[name] = node
            imported[name] = sub.imported.get(name, f"{used}-{engine}")
    merged = Grammar(rules, own.order, None, own.case_sensitive, imported)
    _merged[(syn_id, engine)] = (parts, merged)
    return merged


_merged: dict = {}


def versioned_grammar(specs: Specs, syn_id: str, engine: str, version: str) -> Grammar:
    """The grammar filtered for one version (cached alongside the parsed grammar)."""
    base = load_grammar(specs, syn_id, engine)
    key = (id(base), version)
    if key not in _versioned:
        _versioned[key] = (base, base.for_version(version))  # keep base alive: id() stays unique
    return _versioned[key][1]


_versioned: dict = {}


def lexical_for(specs: Specs, engine: str) -> dict:
    return specs.get("lexical", specs.get("engine", engine)["lexical"])


def grammar_accepts(specs: Specs, syn_id: str, engine: str, version: str, sql: str) -> bool:
    syn = specs.get("syntax", syn_id)
    entry = syn["grammars"][engine]
    g = versioned_grammar(specs, syn_id, engine, version)
    try:
        lexical = specs.get("lexical", entry["lexical"]) if entry.get("lexical") else lexical_for(specs, engine)
        tokens = tokenize(sql, lexical, entry.get("word_pattern"), version)
    except ValueError:  # e.g. unterminated string: not a valid statement
        return False
    # embedded languages (own lexical) have no reserved-word list: all their keywords stay keywords
    reserved = None if entry.get("lexical") else reserved_words(engine, version)
    return matches(g, entry["start"], tokens, reserved)


@lru_cache(maxsize=None)
def reserved_words(engine: str, version: str) -> frozenset[str] | None:
    """The engine's reserved words for a version (generated keyword lists), None without a list."""
    from .keywords import resolve

    found = resolve(engine, version)
    return frozenset(w.upper() for w in found[0]["reserved"]) if found else None


def server_sql(specs: Specs, syn_id: str, engine: str, sql: str, version: str = "0") -> str:
    """The statement sent to the server: the example itself, or wrapped (embedded languages)."""
    wrap = specs.get("syntax", syn_id)["grammars"][engine].get("wrap")
    if not wrap:
        return sql
    return render(wrap, {"literal": quote_literal(lexical_for(specs, engine), sql, version), "sql": sql})


def grammar_should_accept(expect: str) -> bool:
    return expect in ("valid", "semantic-error")


def server_should_accept(expect: str) -> bool:
    return expect == "valid"


def check_versions(specs: Specs, syn_id: str, engine: str) -> list[str]:
    """Versions to check offline: engine series plus every boundary used by examples."""
    syn = specs.get("syntax", syn_id)
    floor = syn["grammars"][engine].get("since", "0")
    points = {v["series"] for v in specs.get("engine", engine)["versions"]}
    for ex in syn["examples"]:
        rng = ex["engines"].get(engine)
        if rng:
            points |= {rng[k] for k in ("since", "until") if k in rng}
    return sorted((p for p in points if parse_version(p) >= parse_version(floor)), key=parse_version)


def examples_for(syn: dict, engine: str, version: str):
    for i, ex in enumerate(syn["examples"]):
        rng = ex["engines"].get(engine)
        if rng is not None and in_range(version, rng):
            yield i, ex


def _edge_puncts(node, first: bool) -> set[str]:
    """Punctuation literals a grammar item can start (first) or end with; references are not followed."""
    kind = node[0]
    if kind == "punct":
        return {node[1]}
    if kind == "alt":
        return set().union(*(_edge_puncts(n, first) for n in node[1]))
    if kind == "seq":
        return _edge_puncts(node[1][0] if first else node[1][-1], first) if node[1] else set()
    if kind in ("opt", "star", "plus"):
        return _edge_puncts(node[1], first)
    if kind == "ver":
        return _edge_puncts(node[2], first)
    if kind == "minus":
        return _edge_puncts(node[1], first)
    return set()


def operator_problems(grammar: Grammar, operators: list[str]) -> list[str]:
    """Literals that cannot match what the dialect's lexer produces: two adjacent punctuation literals that the lexer
    reads as one operator token ('=' '>' for =>), and multi-character punctuation that is no operator of the dialect."""
    ops = set(operators)
    found: set[str] = set()

    def walk(rule: str, node):
        kind = node[0]
        if kind == "punct" and len(node[1]) > 1 and node[1] not in ops:
            found.add(f"rule {rule}: '{node[1]}' is not an operator of the dialect's lexer, so it never matches one token")
        if kind == "seq":
            items = node[1]
            for left, right in zip(items, items[1:]):
                for a in sorted(_edge_puncts(left, False)):
                    for b in sorted(_edge_puncts(right, True)):
                        if a + b in ops:
                            found.add(f"rule {rule}: '{a}' '{b}' never matches, the lexer reads '{a + b}' as one "
                                      f"token (write '{a + b}')")
        for child in node[1] if kind in ("seq", "alt") else [node[1]] if kind in ("opt", "star", "plus") else \
                [node[2]] if kind == "ver" else [node[1], node[2]] if kind == "minus" else []:
            walk(rule, child)

    for name, rule in grammar.rules.items():
        walk(name, rule)
    return sorted(found)


def offline_check(specs: Specs, syn_id: str) -> list[str]:
    syn = specs.get("syntax", syn_id)
    problems = []
    for i, ex in enumerate(syn["examples"]):
        stray = sorted(set(ex.get("setup", {})) - set(ex["engines"]))
        if stray:
            problems.append(f"example {i}: setup for engines it does not run on: {', '.join(stray)}")
    for engine in syn["grammars"]:
        for version in check_versions(specs, syn_id, engine):
            for i, ex in examples_for(syn, engine, version):
                got = grammar_accepts(specs, syn_id, engine, version, ex["sql"])
                if got != grammar_should_accept(ex["expect"]):
                    problems.append(
                        f"example {i} on {engine} {version}: grammar {'accepts' if got else 'rejects'} "
                        f"but expect={ex['expect']}: {ex['sql']}")
    return problems
