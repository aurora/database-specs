"""Statement syntax specs: grammar loading and example checks."""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

from .ebnf import Grammar, GrammarError, Unterminated, matches, parse_grammar, tokenize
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


SHARED_SETTINGS = ("case_sensitive_keywords", "lexical", "word_pattern")


def load_grammar(specs: Specs, syn_id: str, engine: str, _seen: tuple = ()) -> Grammar:
    """The grammar with the rules of the grammars it uses (entry `uses`, same engine, recursively). A rule defined in
    both must be identical, unless the entry lists it in `overrides` (this grammar's definition replaces the used
    one, also where the used grammar refers to it); `imported` names where every taken rule comes from. The used
    grammars must match the entry's case_sensitive_keywords, lexical and word_pattern (their rules are matched with
    the entry's settings)."""
    if syn_id in _seen:
        raise GrammarError(f"grammar uses itself: {' -> '.join(_seen + (syn_id,))}")
    entry = specs.get("syntax", syn_id)["grammars"][engine]
    own = own_grammar(specs, syn_id, engine)
    uses = entry.get("uses", [])
    if not uses:
        return own
    subs = []
    for used in uses:
        used_entry = specs.docs["syntax"].get(used, {}).get("grammars", {}).get(engine)
        if used_entry is None:
            raise GrammarError(f"uses '{used}', which has no {engine} grammar")
        for key in SHARED_SETTINGS:
            if used_entry.get(key) != entry.get(key):
                raise GrammarError(f"uses '{used}', whose {engine} grammar has a different {key} "
                                   f"({used_entry.get(key)!r} here {entry.get(key)!r})")
        try:
            subs.append((used, load_grammar(specs, used, engine, _seen + (syn_id,))))
        except FileNotFoundError as exc:
            raise GrammarError(f"in used grammar {used}: file missing ({exc.filename})") from None
        except GrammarError as exc:
            msg = str(exc)
            raise GrammarError(msg if msg.startswith(("in used grammar", "grammar uses itself"))
                               else f"in used grammar {used}: {msg}") from None
    overrides = set(entry.get("overrides", []))
    parts = (id(own), tuple(uses), tuple(sorted(overrides))) + tuple(id(g) for _, g in subs)
    hit = _merged.get((syn_id, engine))
    if hit and hit[0] == parts:
        return hit[1]
    rules, imported = dict(own.rules), {}
    for used, sub in subs:
        for name, node in sub.rules.items():
            origin = sub.imported.get(name, f"{used}-{engine}")
            if name in rules:
                if rules[name] != node and name not in overrides:
                    where = "this grammar" if name in own.rules else imported[name].removesuffix(f"-{engine}")
                    raise GrammarError(f"rule '{name}' is defined differently in {where} and in "
                                       f"{origin.removesuffix(f'-{engine}')} (list it in the entry's overrides if "
                                       f"this grammar replaces it)")
                continue
            rules[name] = node
            imported[name] = origin
    merged = Grammar(rules, own.order, None, own.case_sensitive, imported)
    _merged[(syn_id, engine)] = (parts, merged, [g for _, g in subs])  # keep the parts alive: id() stays unique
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
        tokens = fragment_tokens(entry, sql, lexical, version)
    except ValueError:  # e.g. unterminated string: not a valid statement
        return False
    # embedded languages (own lexical) have no reserved-word list: all their keywords stay keywords
    reserved = None if entry.get("lexical") else reserved_words(engine, version)
    every = None if entry.get("lexical") else engine_keywords(engine, version)
    return matches(g, entry["start"], tokens, reserved, every)


def fragment_tokens(entry: dict, sql: str, lexical: dict, version: str, terminators: list | None = None,
                    settings: dict | None = None) -> list:
    """The grammar tokens of an example. A fragment with a {{sql}} wrap is tokenized inside its wrap, as the server
    sees it (a fragment alone may lex differently: a leading word such as system is a mysql client command), and the
    wrap's own tokens are cut off again. Offsets are those of `sql`; `terminators` gets the trailing ';'."""
    wrap = entry.get("wrap") or ""
    word_pattern = entry.get("word_pattern")
    if "{{sql}}" not in wrap or "{{literal}}" in wrap or entry.get("lexical"):
        return tokenize(sql, lexical, word_pattern, version, settings, terminators)
    prefix, suffix = wrap.split("{{sql}}", 1)
    pre, suf = tokenize(prefix, lexical, word_pattern, version, settings), tokenize(suffix, lexical, word_pattern, version, settings)
    try:
        full = tokenize(prefix + sql + suffix, lexical, word_pattern, version, settings)
    except Unterminated as exc:
        before = [replace(t, start=t.start - len(prefix), end=t.end - len(prefix)) for t in exc.tokens[len(pre):]]
        raise Unterminated(exc.kind, max(exc.start - len(prefix), 0), exc.end - len(prefix), before) from None
    if len(full) >= len(pre) + len(suf) and full[:len(pre)] == pre and (not suf or full[len(full) - len(suf):] == suf):
        return [replace(t, start=t.start - len(prefix), end=t.end - len(prefix)) for t in full[len(pre):len(full) - len(suf)]]
    return tokenize(sql, lexical, word_pattern, version, settings, terminators)


@lru_cache(maxsize=None)
def reserved_words(engine: str, version: str) -> frozenset[str] | None:
    """The engine's reserved words for a version (generated keyword lists), None without a list."""
    from .keywords import resolve

    found = resolve(engine, version)
    return frozenset(w.upper() for w in found[0]["reserved"]) if found else None


@lru_cache(maxsize=None)
def engine_keywords(engine: str, version: str) -> frozenset[str] | None:
    """Every keyword of the engine for a version (a complete generated list), None without one."""
    from .keywords import resolve

    found = resolve(engine, version)
    if not found or not found[0].get("complete"):
        return None
    return frozenset(w.upper() for w in found[0]["reserved"] + found[0].get("nonreserved", []))


WRAP_PARAMETERS = ("literal", "sql")


def server_sql(specs: Specs, syn_id: str, engine: str, sql: str, version: str = "0") -> str:
    """The statement sent to the server: the example itself, or wrapped (wrap: {{literal}} for languages embedded in
    string literals, {{sql}} for fragments such as expressions)."""
    wrap = specs.get("syntax", syn_id)["grammars"][engine].get("wrap")
    if not wrap:
        return sql
    values = {"sql": sql}
    if "{{literal}}" in wrap:
        values["literal"] = quote_literal(lexical_for(specs, engine), sql, version)
    return render(wrap, values)


def grammar_should_accept(expect: str, gap: str | None = None) -> bool:
    """What the grammar must answer: what the server parses, inverted for a known gap (README, "Known grammar
    gaps")."""
    parses = expect in ("valid", "semantic-error")
    return not parses if gap else parses


def gap_problem(ex: dict) -> str | None:
    """A gap must point the right way: strict = the server parses it, loose = a syntax error on the server."""
    gap = ex.get("gap")
    if gap == "strict" and ex["expect"] == "invalid":
        return "gap: strict needs expect valid or semantic-error (the server parses the statement)"
    if gap == "loose" and ex["expect"] != "invalid":
        return "gap: loose needs expect invalid (the server rejects the syntax)"
    return None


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


def grammar_versions(specs: Specs, syn_id: str, engine: str) -> set[str]:
    """The versions of the merged grammar's own annotations (/* @since X */, /* @until Y */)."""
    found: set[str] = set()

    def walk(node):
        if isinstance(node, tuple):
            if node and node[0] == "ver":
                found.update(v for v in node[1].values() if isinstance(v, str))
            for part in node[1:]:
                walk(part)
        elif isinstance(node, list):
            for part in node:
                walk(part)

    for rule in load_grammar(specs, syn_id, engine).rules.values():
        walk(rule)
    return found


def late_rules(specs: Specs, syn_id: str, engine: str) -> list[str]:
    """Rules of used grammars that start later (`since`) than this one and can be reached in a version before that:
    a reference to them needs /* @since X */. Between two annotation versions a grammar does not change, so these
    versions decide."""
    def since(sid: str) -> str:
        return specs.get("syntax", sid)["grammars"][engine].get("since", "0")

    first = parse_version(since(syn_id))
    chain, todo = [], [syn_id]
    while todo:
        sid = todo.pop()
        if sid not in chain:
            chain.append(sid)
            todo += specs.get("syntax", sid)["grammars"][engine].get("uses", [])
    if all(parse_version(since(sid)) <= first for sid in chain):
        return []
    # a rule belongs to the oldest grammar whose definition is the merged one: an override of a later grammar replaces
    # the older definition everywhere, so that rule starts with the later grammar
    merged = load_grammar(specs, syn_id, engine).rules
    starts: dict[str, tuple[str, str]] = {}  # rule -> (since, spec)
    for sid in chain:
        for name, node in own_grammar(specs, sid, engine).rules.items():
            if merged[name] == node and (name not in starts or parse_version(since(sid)) < parse_version(starts[name][0])):
                starts[name] = (since(sid), sid)
    last = max(parse_version(s) for s, _ in starts.values())
    points = sorted({since(syn_id)} | {v for v in grammar_versions(specs, syn_id, engine)
                                       if first < parse_version(v) < last}, key=parse_version)
    out: dict[str, str] = {}
    for version in points:
        rules = versioned_grammar(specs, syn_id, engine, version).rules
        seen, todo = set(), [specs.get("syntax", syn_id)["grammars"][engine]["start"]]
        while todo:
            name = todo.pop()
            if name in seen or name not in rules:
                continue
            seen.add(name)
            start, sid = starts[name]
            if parse_version(start) > parse_version(version):
                out.setdefault(name, f"reaches rule '{name}' of {sid}, which starts at {start}, in version {version}: "
                                     f"put /* @since {start} */ before the reference")
            else:
                todo += Grammar({name: rules[name]}, []).references()
    return [out[name] for name in sorted(out)]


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


def operator_problems(grammar: Grammar, lexical: dict) -> list[str]:
    """Literals that cannot match what the dialect's lexer produces: two adjacent punctuation literals that the lexer
    reads as one operator token ('=' '>' for =>, '-' '|' '-' for PostgreSQL's -|-), and multi-character punctuation
    that the lexer does not read as one token."""
    from .lexer import Lexer

    lexer = Lexer(lexical, grammar=True)
    cache: dict[str, int] = {}

    def count(text: str) -> int:
        if text not in cache:
            # after a word: not at a statement start, where some lexers see client commands (SQLite .tables)
            cache[text] = sum(1 for tok in lexer.tokens("x " + text) if tok.kind not in ("whitespace", "comment")) - 1
        return cache[text]

    found: set[str] = set()

    def walk(rule: str, node):
        kind = node[0]
        if kind == "punct" and len(node[1]) > 1 and count(node[1]) != 1:
            found.add(f"rule {rule}: '{node[1]}' is not an operator of the dialect's lexer, so it never matches one token")
        if kind == "seq":
            items = node[1]
            for left, right in zip(items, items[1:]):
                for a in sorted(_edge_puncts(left, False)):
                    for b in sorted(_edge_puncts(right, True)):
                        if count(a + b) < count(a) + count(b):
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
        if (gp := gap_problem(ex)):
            problems.append(f"example {i}: {gp}")
    for engine in syn["grammars"]:
        versions = check_versions(specs, syn_id, engine)
        # gap examples also at the grammar's own boundaries: a gap that an annotation closes inside a series
        floor = parse_version(syn["grammars"][engine].get("since", "0"))
        extra = {v for v in grammar_versions(specs, syn_id, engine) - set(versions) if parse_version(v) >= floor}
        for version in sorted(set(versions) | extra, key=parse_version):
            for i, ex in examples_for(syn, engine, version):
                if version in extra and not ex.get("gap"):
                    continue
                got = grammar_accepts(specs, syn_id, engine, version, ex["sql"])
                if got != grammar_should_accept(ex["expect"], ex.get("gap")):
                    if ex.get("gap"):
                        problems.append(f"example {i} on {engine} {version}: the {ex['gap']} gap is closed (the grammar "
                                        f"now agrees with expect={ex['expect']}): remove `gap` or narrow its range: {ex['sql']}")
                    else:
                        problems.append(
                            f"example {i} on {engine} {version}: grammar {'accepts' if got else 'rejects'} "
                            f"but expect={ex['expect']}: {ex['sql']}")
    return problems
