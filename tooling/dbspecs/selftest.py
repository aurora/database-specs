"""Regression checks of the grammar machinery (imports, built-ins, grammar tokens) that no spec in the repository
exercises; `dbspecs validate` runs them. Each check builds throw-away grammars in a temporary directory."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .ebnf import GrammarError, expected_next, failure, matches, parse_grammar, tokenize
from .specs import Specs


class _Specs:
    """The part of Specs that grammar loading reads, for grammars written to a temporary directory."""

    def __init__(self, root: Path, grammars: dict[str, tuple[str, dict]]):
        self.docs = {"syntax": {}}
        self.paths = {}
        for syn_id, (text, entry) in grammars.items():
            d = root / syn_id
            d.mkdir()
            (d / "x.ebnf").write_text(text, encoding="utf-8")
            self.docs["syntax"][syn_id] = {"grammars": {"e": {"file": "x.ebnf", "start": "s", **entry}}}
            self.paths[("syntax", syn_id)] = d / "syntax.yaml"

    def get(self, kind, ident):
        return self.docs[kind][ident]

    def path(self, kind, ident):
        return self.paths[(kind, ident)]


def _load(grammars: dict[str, tuple[str, dict]], syn_id: str):
    from .syntax import load_grammar

    with tempfile.TemporaryDirectory() as tmp:
        return load_grammar(_Specs(Path(tmp), grammars), syn_id, "e")


def _error(grammars, syn_id) -> str:
    try:
        _load(grammars, syn_id)
    except GrammarError as exc:
        return str(exc)
    return ""


def _accepts(grammar, sql: str, lexical: dict, version: str = "0") -> bool:
    return matches(grammar.for_version(version), "s", tokenize(sql, lexical, version=version))


def check(specs: Specs) -> list[str]:
    problems: list[str] = []
    pg = specs.get("lexical", "postgresql")

    def expect(cond: bool, what: str):
        if not cond:
            problems.append(f"selftest: {what}")

    base = ("x ::= hook 'X'\nhook ::= 'H'\n", {})
    # diamond: two branches use the same grammar, identical rules merge
    g = _load({"d": base, "l": ("lr ::= 'L' x\n", {"uses": ["d"]}), "r": ("rr ::= 'R' x\n", {"uses": ["d"]}),
               "top": ("s ::= 'T' lr rr\n", {"uses": ["l", "r"]})}, "top")
    expect(_accepts(g, "T L H X R H X", pg), "diamond import without overrides merges")
    expect(g.imported.get("hook") == "d-e", "an imported rule names the grammar that defines it")
    # diamond where one branch overrides a shared rule: the top grammar must decide
    grammars = {"d": base, "l": ("t ::= 'L'\nhook ::= 'HL'\n", {"uses": ["d"], "overrides": ["hook"]}),
                "r": ("u ::= 'R'\n", {"uses": ["d"]}), "top": ("v ::= 'T'\n", {"uses": ["l", "r"]})}
    expect("defined differently" in _error(grammars, "top"), "diamond with a one-sided override is rejected")
    # transitive override: the user's rule replaces it inside the used grammar's rules
    g = _load({"d": base, "m": ("t ::= 'M' x\n", {"uses": ["d"]}),
               "top": ("s ::= 'Q'\nhook ::= 'HT'\n", {"uses": ["m"], "overrides": ["hook"]})}, "top")
    expect(matches(g.for_version("0"), "t", tokenize("M HT X", pg)), "transitive override applies inside used rules")
    expect(not matches(g.for_version("0"), "t", tokenize("M H X", pg)), "overridden rule is gone")
    expect("uses itself" in _error({"a": ("s ::= 'A'\n", {"uses": ["b"]}), "b": ("s2 ::= 'B'\n", {"uses": ["a"]})}, "a"),
           "import cycle is reported")
    expect("different case_sensitive_keywords" in
           _error({"d": base, "top": ("s ::= x\n", {"uses": ["d"], "case_sensitive_keywords": True})}, "top"),
           "imports with other keyword case handling are rejected")
    expect("no e grammar" in _error({"top": ("t ::= 'T'\n", {"uses": ["nosuch"]})}, "top"),
           "a used spec without a grammar for the engine is reported")
    expect("name of a built-in" in _error({"top": ("s ::= label\nlabel ::= 'L'\n", {})}, "top"),
           "a rule may not take a built-in's name")
    expect("in used grammar d" in _error({"d": ("x ::= nope(\n", {}), "top": ("t ::= x\n", {"uses": ["d"]})}, "top"),
           "an error inside a used grammar names it")
    # a used grammar that starts later: every way to its rules needs @since; rules an older grammar has too are fine
    def late(top: str, *others) -> list[str]:
        from .syntax import late_rules

        grammars = {"new": ("m ::= 'M' shared\nshared ::= 'S'\n", {"since": "15"}),
                    "old": ("o ::= shared\nshared ::= 'S'\n", {"since": "11"}),
                    "top": (top, {"since": "11", "uses": ["new", "old", *(n for n, _ in others)]}), **dict(others)}
        with tempfile.TemporaryDirectory() as tmp:
            return late_rules(_Specs(Path(tmp), grammars), "top", "e")

    expect(late("s ::= 'T' o | /* @since 15 */ m\n") == [], "a guarded reference to a later grammar is accepted")
    expect(len(late("s ::= 'T' o | m\n")) == 1, "an unguarded reference to a later grammar is reported")
    expect(len(late("s ::= 'T' o | /* @since 13 */ m\n")) == 1, "a guard that starts too early is reported")
    expect(late("s ::= 'T' o\n") == [], "an unreachable rule of a later grammar is accepted")
    between = ("mid", ("x ::= m\n", {"since": "11", "uses": ["new"]}))
    expect(len(late("s ::= x\n", between)) == 1, "a later grammar reached through another used grammar is reported")
    expect(len(late("s ::= 'T' o | m | m2\n", ("new2", ("m2 ::= 'M2'\n", {"since": "15"})))) == 2,
           "every unguarded rule is reported")
    hook = {"base": ("x ::= hook 'X'\nhook ::= 'H'\n", {"since": "11"}),
            "new": ("m ::= x\nhook ::= 'NEW'\n", {"since": "15", "uses": ["base"], "overrides": ["hook"]}),
            "top": ("s ::= 'T' x\n", {"since": "11", "uses": ["new"]})}
    with tempfile.TemporaryDirectory() as tmp:
        from .syntax import late_rules

        expect(len(late_rules(_Specs(Path(tmp), hook), "top", "e")) == 1,
               "a rule of an older grammar that a later one overrides is reported")
    # merged keywords: identifier excludes keywords of the used grammar too, label does not
    g = _load({"d": ("e ::= 'CASE'\n", {}), "top": ("s ::= 'AS' ( identifier | 'X' e )\nt ::= 'AS' label\n",
                                                    {"uses": ["d"]})}, "top")
    expect(not _accepts(g, "AS case", pg), "identifier excludes the keywords of used grammars")
    expect(matches(g.for_version("0"), "t", tokenize("AS case", pg)), "label takes every word")
    # PostgreSQL grammar tokens: operator runs, parameters
    toks = [(t.text, t.sub) for t in tokenize("a = = 1", pg)]
    expect(toks == [("a", ""), ("=", "operator"), ("=", "operator"), ("1", "")], "a = = 1 is two operator tokens")
    expect([t.text for t in tokenize("a=-1", pg)] == ["a", "=", "-", "1"], "a=-1 strips the trailing sign")
    expect([t.text for t in tokenize("x@-@y", pg)] == ["x", "@-@", "y"], "@-@ is one operator")
    expect([t.text for t in tokenize("$1.f", pg)] == ["$", "1", ".", "f"], "$1.f spells the parameter out")
    # where a grammar stops
    def stop(text, sql, reserved=frozenset({"SELECT", "ORDER", "FROM"})):
        f = failure(parse_grammar(text).for_version("0"), "s", tokenize(sql, pg), set(reserved))
        return f and (f.index, f.expected, f.loose)

    expect(stop("s ::= 'A' 'B'? ( ',' | 'C' )\n", "a x") == (1, ["','", "'B'", "'C'"], False), "all tokens tried are expected")
    # roles of names: reported, never part of what matches
    def takes(text, sql):
        return matches(parse_grammar(text).for_version("0"), "s", tokenize(sql, pg), {"SELECT", "ORDER", "FROM"})

    expect(stop("s ::= 'A' identifier:table | 'A' label:schema '.' label:table\n", "a")[1] == ["identifier:table", "label:schema"],
           "names are reported with their roles")
    expect(stop("s ::= 'A' n:table '.' n\nn ::= ( identifier - 'X' ) | text_string\n", "a b .")[1] == ["identifier", "text_string"]
           and stop("s ::= 'A' n:table '.' n\nn ::= ( identifier - 'X' ) | text_string\n", "a")[1] == ["identifier:table", "text_string"],
           "a role on a rule goes to its names, only there")
    expect(stop("s ::= 'A' q:table\nq ::= ( p:schema '.' )? p\np ::= label\n", "a")[1] == ["label:schema", "label:table"],
           "through rules, except where a rule is referred to with its own role")
    expect(takes("s ::= 'A' n:table\nn ::= identifier '(' n:column ')' | identifier\n", "a f(f(b))"), "a role on a recursive rule")
    expect(not takes("s ::= 'A' unreserved_identifier:table\n", "a order"), "a role does not change what matches")
    for bad in ("s ::= identifier:nothing\n", "s ::= number:column\n"):
        try:
            parse_grammar(bad)
            expect(False, f"{bad.strip()} is an error")
        except GrammarError:
            pass
    expect(expected_next(parse_grammar("s ::= 'A' identifier:column ( ',' 'B' )?\n").for_version("0"), "s", tokenize("a x", pg))
           == (["','", "end"], False), "what can follow a complete statement")
    dotted = parse_grammar("s ::= 'A' ( label:alias '.' )? unreserved_identifier:column\n").for_version("0")
    expect(expected_next(dotted, "s", tokenize("a order", pg), {"ORDER"}) is None
           and expected_next(dotted, "s", tokenize("a x", pg), {"ORDER"}) == (["'.'", "end"], False),
           "a reserved word at the end is not taken as the qualifier of a name only")
    expect(expected_next(parse_grammar("s ::= 'A' 'B'\n").for_version("0"), "s", tokenize("a c", pg)) is None, "no answer after an error")
    expect(stop("s ::= 'A' number?\n", "a b") == (1, ["number", "end"], False), "end where the statement can end")
    expect(stop("s ::= 'A' identifier - 'B' 'C'\n", "a b c")[:2] == (1, ["identifier"]), "B of A - B is not expected")
    expect(stop("s ::= 'A' expression 'B' | 'A' 'X' 'C'\n", "a x d")[2], "a loose way to the token is loose")
    expect(not stop("s ::= 'A' ( expression 'B' | 'X' ) 'C'\n", "z")[2], "a loose way elsewhere is not")
    expect(stop("s ::= 'A' ( label '.' )? unreserved_identifier\n", "a order x")[0] == 1, "a reserved word only as a qualifier")
    expect(stop("s ::= 'A' label '.' label '.' label\n", "a x.order y")[0] == 4, "not the word after a dot")
    expect(stop("s ::= 'A' label '.' label\n", "a b c")[0] == 2, "a word that is not reserved is no wrong qualifier")
    expect(stop("s ::= 'A' token 'B' | 'A' 'X' 'C'\n", "a x d")[2], "a way through token is loose")
    expect(stop("s ::= 'A' ( identifier - token ) 'B' | 'A' 'X' 'C'\n", "a x d")[2], "a loose B of A - B makes the answer loose")
    expect(stop("s ::= token ( identifier - token ) 'Z' | 'A' 'B' 'C'\n", "a b z")[2], "also on a way that is loose already")
    expect(not stop("s ::= 'A' ( identifier - 'X' ) 'B' | 'A' 'X' 'C'\n", "a x d")[2], "a sure B does not")
    expect(stop("s ::= 'A' ( ( identifier - r ) | r )\nr ::= 'B' 'C'\n", "a b d") == (2, ["'C'", "end"], False),
           "what a rule tries inside B is not remembered as expected or as not expected")
    return problems
