"""W3C-style EBNF subset: parse, filter by version, match SQL token streams.

Grammar syntax (compatible with https://www.bottlecaps.de/rr/ui):
    rule      ::= expression
    expression: alternatives separated by '|', items in sequence,
                items are 'keyword' / "punct", rule references, ( groups ),
                followed by an optional ?, * or +.
    exception A - B: what A matches, except token runs that B matches too (W3C EBNF); for
                names that the server does not take in one slot, e.g. unreserved_identifier - 'SAVEPOINT'.
                Keywords written directly in B do not count as keywords of the grammar; a rule referenced in B
                is an ordinary rule, so its keywords do.
    keywords  word literals ('SELECT') match a word token ignoring case; with case_sensitive (a grammar entry's
              case_sensitive_keywords: embedded languages such as FTS5 where 'and' is a term) they match exactly,
              and the identifier / word exclusions compare exactly too
    comments  /* ... */ are ignored, except version annotations:
              /* @since 8.0.13 */  /* @until 10.6 */  /* @since 10.2 @until 11 */
              which apply to the single item that follows (wrap sequences in parens).

Built-in terminals (not defined in grammar files):
    identifier      unquoted word that is not a keyword of this grammar, or a quoted identifier;
                    with the engine's reserved-word list only the grammar keywords that the engine
                    reserves are excluded (non-reserved keywords such as KEY or DATA are names too)
    plain_identifier
                    unquoted word that is no keyword of the engine at all (reserved or not, by its generated keyword
                    list; without a complete list like unreserved_identifier), or a quoted identifier (slots where
                    the server's parser takes only IDENT: PostgreSQL's EXTRACT field, an alias without AS before 14)
    word            unquoted word that is not a keyword of this grammar at all (function and option
                    names in slots where a grammar keyword means something else)
                    "keyword of this grammar" counts the keywords of every version, also those whose
                    annotation excludes them for the version checked
    label           any unquoted word, keywords and reserved words included, or a quoted identifier (slots where
                    the server takes every word as a name: an alias after AS, a field after '.')
    A grammar may not define a rule with the name of a built-in.
    roles           label:table: a name built-in with what the name stands for (ROLES); it changes nothing in what
                    matches, only what is reported as expected. On a rule (name:table) the role goes to every name in it
                    that has none of its own, through the rules it refers to; names in B of A - B have no role
    "keyword of this grammar": with imports (syntax entry uses) the keywords of the merged grammar
    operator        one operator token of the dialect's lexer: an entry of its operators list, or with
                    generic_operators (PostgreSQL) any run of operator characters it reads as one token, a single
                    character included; other single characters ('+' where the dialect has no operator rule) are no
                    operator tokens
    string_literal  quoted string as defined by the engine's lexical spec, including prefixed
                    forms (N'x', X'00', b'1', E'x', _utf8mb4'x')
    text_string     character string without a national / hex / bit / charset prefix: plain
                    quotes, escape strings (E'x'), unicode strings (U&'x') and dollar quotes
    unreserved_identifier
                    like identifier, but also excludes every reserved word of the engine (slots
                    where the server takes a bare name only if it is not reserved)
    integer         digits
    number          integer, decimal, exponent (1.5e3) or hex (0x1F) number
    expression      non-empty, parenthesis-balanced token run without top-level ','
                    (a deliberately loose stand-in for a full expression grammar)
    tokens          non-empty, parenthesis-balanced token run that may contain ',' (a SELECT list)
    token           any single token except brackets, ',' and ';'; with the exception operator a grammar builds
                    an expression that stops at its clause keywords:
                    expr ::= ( '(' tokens? ')' | token - clause_keyword )+

AST nodes are tuples:
    ("seq", [nodes]) ("alt", [nodes]) ("opt", node) ("star", node) ("plus", node)
    ("kw", text) ("punct", text) ("ref", name[, role]) ("ver", {"since"/"until"}, node) ("minus", node, node)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from .specs import in_range

BUILTINS = ("identifier", "unreserved_identifier", "plain_identifier", "word", "label", "operator", "string_literal",
            "text_string", "integer", "number", "expression", "tokens", "token")

# lexical string kinds that text_string accepts
TEXT_STRING_KINDS = frozenset({"string", "escape-string", "unicode", "dollar-quoted"})


class GrammarError(ValueError):
    pass


# --- grammar parsing --------------------------------------------------------

_EBNF_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>/\*.*?\*/)
  | (?P<define>::=)
  | (?P<quoted>'[^']*'|"[^"]*")
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*(?::[a-z][a-z-]*)?)
  | (?P<op>[()|?*+-])
    """,
    re.S | re.X,
)
# the name built-ins, and what a name in a statement can stand for (README, "Name roles")
NAMES = ("identifier", "unreserved_identifier", "plain_identifier", "word", "label")
ROLES = ("database", "schema", "table", "alias", "column", "field", "function", "procedure", "type", "index", "partition",
         "constraint", "collation", "charset", "cursor", "window", "variable", "parameter", "option", "object", "sequence", "query-block",
         "new-alias", "new-column", "new-cte", "new-window", "new-name")

_ANNOTATION = re.compile(r"@(since|until)\s+([0-9]+(?:\.[0-9]+){0,2})")


def _ebnf_tokens(text: str):
    pos = 0
    out = []
    while pos < len(text):
        m = _EBNF_TOKEN.match(text, pos)
        if not m:
            line = text.count("\n", 0, pos) + 1
            raise GrammarError(f"line {line}: unexpected {text[pos:pos + 20]!r}")
        kind = m.lastgroup
        value = m.group(kind)
        if kind == "comment":
            ann = dict(_ANNOTATION.findall(value))
            if ann:
                out.append(("ann", ann))
        elif kind != "ws":
            out.append((kind, value))
        pos = m.end()
    return out


@dataclass
class Grammar:
    rules: dict[str, tuple]
    order: list[str]
    # keywords of the whole grammar, kept by for_version: a keyword introduced in a later version
    # (/* @since 14 */ 'CURRENT_ROLE') is still no name in earlier ones
    all_versions_keywords: frozenset[str] | None = None
    # keywords match exactly (as written) instead of ignoring case
    case_sensitive: bool = False
    # rules taken from grammars this one uses (syntax entry `uses`): rule -> anchor prefix "<syntax id>-<engine>" of
    # the grammar that defines it; `order` lists the grammar's own rules only
    imported: dict[str, str] = field(default_factory=dict)
    _roles: "Grammar | None" = field(default=None, repr=False, compare=False)

    def keywords(self) -> set[str]:
        if self.all_versions_keywords is not None:
            return set(self.all_versions_keywords)
        found: set[str] = set()

        def walk(n):
            if n[0] == "kw":
                found.add(n[1])
            elif n[0] in ("seq", "alt"):
                for c in n[1]:
                    walk(c)
            elif n[0] in ("opt", "star", "plus"):
                walk(n[1])
            elif n[0] == "ver":
                walk(n[2])
            elif n[0] == "minus":  # the excluded words are no keywords
                walk(n[1])

        for r in self.rules.values():
            walk(r)
        return found

    def references(self) -> set[str]:
        found: set[str] = set()

        def walk(n):
            if n[0] == "ref":
                found.add(n[1])
            elif n[0] in ("seq", "alt"):
                for c in n[1]:
                    walk(c)
            elif n[0] in ("opt", "star", "plus"):
                walk(n[1])
            elif n[0] == "ver":
                walk(n[2])
            elif n[0] == "minus":
                walk(n[1])
                walk(n[2])

        for r in self.rules.values():
            walk(r)
        return found

    def undefined(self) -> set[str]:
        return {r for r in self.references() if r not in self.rules and r not in BUILTINS}

    def with_roles(self) -> "Grammar":
        """The grammar the matcher reads: a rule referred to with a role becomes a rule of its own, `name:table`, whose
        names have that role. Rules without names stay shared."""
        if self._roles is not None:
            return self._roles
        rules: dict[str, tuple] = {}
        reaches: dict[str, bool] = {}

        def has_names(rule: str) -> bool:
            if rule not in reaches:
                seen, todo, found = {rule}, [rule], False
                while todo and not found:
                    for name in sorted(Grammar({"r": self.rules[todo.pop()]}, []).references()):
                        found = found or name in NAMES
                        if name in self.rules and name not in seen:
                            seen.add(name)
                            todo.append(name)
                reaches[rule] = found
            return reaches[rule]

        todo: list[tuple[str, str | None]] = [(name, None) for name in self.rules]

        def give(n, role):
            kind = n[0]
            if kind == "ref":
                name, own = n[1], n[2] if len(n) > 2 else role
                if name not in self.rules:
                    return ("ref", name, own) if own and name in NAMES else ("ref", name)
                if not own or not has_names(name):
                    return ("ref", name)
                todo.append((name, own))
                return ("ref", f"{name}:{own}")
            if kind in ("seq", "alt"):
                return (kind, [give(c, role) for c in n[1]])
            if kind in ("opt", "star", "plus"):
                return (kind, give(n[1], role))
            if kind == "ver":
                return ("ver", n[1], give(n[2], role))
            if kind == "minus":
                return ("minus", give(n[1], role), give(n[2], None))
            return n

        while todo:
            name, role = todo.pop()
            key = f"{name}:{role}" if role else name
            if key not in rules:
                rules[key] = ()  # being built
                rules[key] = give(self.rules[name], role)
        self._roles = Grammar(rules, self.order, frozenset(self.keywords()), self.case_sensitive, self.imported)
        self._roles._roles = self._roles
        return self._roles

    def without_role(self, start: str) -> list[str]:
        """Rules reachable from start with a name that has no role (outside B of A - B), `rule:role` as the matcher
        names them."""
        rules = self.with_roles().rules
        seen, todo, out = {start}, [start], set()

        def walk(n, rule):
            kind = n[0]
            if kind == "ref":
                if n[1] in rules:
                    if n[1] not in seen:
                        seen.add(n[1])
                        todo.append(n[1])
                elif n[1] in NAMES and len(n) < 3:
                    out.add(rule)
            elif kind in ("seq", "alt"):
                for c in n[1]:
                    walk(c, rule)
            elif kind in ("opt", "star", "plus", "minus"):
                walk(n[1], rule)
            elif kind == "ver":
                walk(n[2], rule)

        while todo:
            rule = todo.pop()
            walk(rules[rule], rule)
        return sorted(out)

    def for_version(self, version: str) -> "Grammar":
        return Grammar({k: normalize(filter_version(v, version) or ("seq", [])) for k, v in self.rules.items()},
                       self.order, frozenset(self.keywords()), self.case_sensitive, self.imported)


def parse_grammar(text: str, case_sensitive: bool = False) -> Grammar:
    """case_sensitive: keywords keep their spelling and match exactly (otherwise they are stored in upper case)."""
    toks = _ebnf_tokens(text)
    rules: dict[str, tuple] = {}
    order: list[str] = []
    i = 0

    def peek(k=0):
        return toks[i + k] if i + k < len(toks) else (None, None)

    def at_rule_start():
        return peek()[0] == "name" and peek(1)[0] == "define"

    def parse_alt():
        nonlocal i
        alts = [parse_seq()]
        while peek() == ("op", "|"):
            i += 1
            alts.append(parse_seq())
        return alts[0] if len(alts) == 1 else ("alt", alts)

    def parse_seq():
        nonlocal i
        items = []
        while True:
            kind, val = peek()
            if kind is None or at_rule_start() or (kind == "op" and val in "|)"):
                break
            ann = None
            if kind == "ann":
                ann = val
                i += 1
            item = parse_item()
            items.append(("ver", ann, item) if ann else item)
        return items[0] if len(items) == 1 else ("seq", items)

    def parse_item():
        nonlocal i
        kind, val = peek()
        if kind == "quoted":
            text = val[1:-1]
            word = text if case_sensitive else text.upper()
            node = ("kw", word) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text) else ("punct", text)
            i += 1
        elif kind == "name":
            name, _, role = val.partition(":")
            if role and role not in ROLES:
                raise GrammarError(f"unknown role '{role}' in {val} (ROLES in ebnf.py)")
            if role and name in BUILTINS and name not in NAMES:
                raise GrammarError(f"{val}: {name} is no name")
            node = ("ref", name, role) if role else ("ref", val)
            i += 1
        elif (kind, val) == ("op", "("):
            i += 1
            node = parse_alt()
            if peek() != ("op", ")"):
                raise GrammarError(f"expected ')' near token {i}: {peek()}")
            i += 1
        else:
            raise GrammarError(f"unexpected token {peek()}")
        kind, val = peek()
        if kind == "op" and val in "?*+":
            i += 1
            node = ({"?": "opt", "*": "star", "+": "plus"}[val], node)
        if peek() == ("op", "-"):
            i += 1
            node = ("minus", node, parse_item())
        return node

    while i < len(toks):
        if not at_rule_start():
            raise GrammarError(f"expected 'name ::=' but got {peek()}")
        name = peek()[1]
        i += 2
        if name in rules:
            raise GrammarError(f"rule '{name}' defined twice")
        if name in BUILTINS:
            raise GrammarError(f"rule '{name}' has the name of a built-in")
        rules[name] = parse_alt()
        order.append(name)
    return Grammar(rules, order, case_sensitive=case_sensitive)


def normalize(node):
    """Flatten nested sequences / alternatives and unwrap single-element ones."""
    kind = node[0]
    if kind in ("seq", "alt"):
        kids = []
        for c in (normalize(c) for c in node[1]):
            if c[0] == kind:
                kids.extend(c[1])
            else:
                kids.append(c)
        return kids[0] if len(kids) == 1 else (kind, kids)
    if kind in ("opt", "star", "plus"):
        return (kind, normalize(node[1]))
    if kind == "ver":
        return ("ver", node[1], normalize(node[2]))
    if kind == "minus":
        return ("minus", normalize(node[1]), normalize(node[2]))
    return node


def filter_version(node, version: str):
    """Remove items whose annotation excludes `version`. Returns None if nothing is left."""
    kind = node[0]
    if kind == "ver":
        return filter_version(node[2], version) if in_range(version, node[1]) else None
    if kind == "seq":
        kids = [k for k in (filter_version(c, version) for c in node[1]) if k is not None]
        return ("seq", kids)
    if kind == "alt":
        kids = [k for k in (filter_version(c, version) for c in node[1]) if k is not None]
        if not kids:
            return None
        return kids[0] if len(kids) == 1 else ("alt", kids)
    if kind in ("opt", "star"):
        inner = filter_version(node[1], version)
        return (kind, inner) if inner is not None else ("seq", [])
    if kind == "plus":
        inner = filter_version(node[1], version)
        return ("plus", inner) if inner is not None else None
    if kind == "minus":
        base = filter_version(node[1], version)
        if base is None:
            return None
        excl = filter_version(node[2], version)
        return ("minus", base, excl) if excl is not None else base
    return node


# --- pretty printing --------------------------------------------------------

def to_ebnf(node, ctx: str = "top") -> str:
    """Render an AST back to W3C EBNF. ctx: top | seq | postfix (decides parentheses)."""
    kind = node[0]
    if kind == "kw":
        return f"'{node[1]}'"
    if kind == "punct":
        q = '"' if "'" in node[1] else "'"
        return f"{q}{node[1]}{q}"
    if kind == "ref":
        return ":".join(node[1:])
    if kind == "seq":
        if not node[1]:
            return "()"
        text = " ".join(to_ebnf(c, "seq") for c in node[1])
        return f"( {text} )" if ctx == "postfix" and len(node[1]) > 1 else text
    if kind == "alt":
        text = " | ".join(to_ebnf(c, "top") for c in node[1])
        return text if ctx == "top" else f"( {text} )"
    if kind in ("opt", "star", "plus"):
        return to_ebnf(node[1], "postfix") + {"opt": "?", "star": "*", "plus": "+"}[kind]
    if kind == "ver":
        ann = " ".join(f"@{k} {v}" for k, v in node[1].items())
        return f"/* {ann} */ {to_ebnf(node[2], 'postfix')}"
    if kind == "minus":
        text = f"{to_ebnf(node[1], 'postfix')} - {to_ebnf(node[2], 'postfix')}"
        return f"( {text} )" if ctx == "postfix" else text
    raise ValueError(node)


def grammar_to_ebnf(grammar: "Grammar") -> str:
    width = max((len(n) for n in grammar.order), default=0)
    return "\n".join(f"{name.ljust(width)} ::= {to_ebnf(grammar.rules[name])}" for name in grammar.order) + "\n"


# --- SQL tokenizer (driven by the lexical spec) -----------------------------

@dataclass(frozen=True)
class Tok:
    kind: str  # word | qident | string | number | punct
    text: str
    sub: str = ""  # strings: the lexical kind (string, national, hex, escape-string, dollar-quoted, ...)
    start: int = field(default=-1, compare=False)  # where it stands in the text (string indices)
    end: int = field(default=-1, compare=False)


GRAMMAR_TOKEN = {"word": "word", "identifier": "qident", "string": "string", "number": "number",
                 "operator": "punct", "punctuation": "punct", "terminator": "punct", "parameter": "punct"}


class Unterminated(ValueError):
    """A quote or comment without its end; `tokens`: the grammar tokens before it."""

    def __init__(self, kind: str, start: int, end: int, tokens: list[Tok] = ()):
        super().__init__(f"unterminated {kind}")
        self.kind, self.start, self.end, self.tokens = kind, start, end, list(tokens)


def _may_stay_open(t) -> bool:
    """A comment that the dialect lets run to the end of the input."""
    allowed = t.rule.get("may_stay_open") if t.kind == "comment" and t.rule else None
    return allowed == "always" or allowed == "with-content" and t.end - t.start > len(t.rule["open"])


def tokenize(sql: str, lexical: dict, word_pattern: str | None = None, version: str = "0",
             settings: dict | None = None, terminators: list[Tok] | None = None) -> list[Tok]:
    """Grammar tokens: the reference lexer (lexer.py) without variables (grammars spell them out), comments and
    client commands dropped, a trailing ';' removed (into `terminators`). A parameter is spelled out as its sign (one character) and the
    rest ($1: '$' and the integer 1; the lexer finds where it ends, so $1.f is $ 1 . f). Operator tokens of the
    lexer keep sub "operator" (built-in operator). word_pattern overrides what a bare word is (languages embedded
    in strings). An unterminated quote or comment raises ValueError (a comment not where the dialect allows it:
    may_stay_open)."""
    from .lexer import Lexer
    from .specs import parse_version

    lexer = Lexer(lexical, parse_version(version), settings or {}, word_pattern, grammar=True)
    out: list[Tok] = []
    for t in lexer.tokens(sql):
        if t.unterminated and not _may_stay_open(t):
            raise Unterminated(t.kind, t.start, t.end, out)
        kind = GRAMMAR_TOKEN.get(t.kind)
        if kind is None:
            continue
        text = sql[t.start:t.end]
        if t.kind == "parameter":
            out.append(Tok("punct", text[0], "", t.start, t.start + 1))  # ? $ : @ - one character in every dialect
            rest = text[1:]
            if rest:
                out.append(Tok("number" if re.fullmatch("[0-9]+", rest) else "word", rest, "", t.start + 1, t.end))
            continue
        if kind == "qident":
            out.append(Tok("qident", t.value, "", t.start, t.end))
        elif kind == "string":
            out.append(Tok("string", t.value, t.sub or "string", t.start, t.end))
        else:
            out.append(Tok(kind, text, "operator" if t.kind == "operator" else "", t.start, t.end))
    while out and out[-1] == Tok("punct", ";"):
        last = out.pop()
        if terminators is not None:
            terminators.insert(0, last)
    return out


# --- matching ---------------------------------------------------------------

LOOSE, WAY_BITS = 1, 1


class Trace:
    """What the matcher tried (diagnose): per position and way to it the terminals tried there. A way is LOOSE when a
    loose built-in took part, else 0."""

    def __init__(self, at: int | None = None):
        self.at = at  # only what is tried at this position is of interest
        self.tried: dict[int, dict[int, dict[str, None]]] = {}  # position -> way -> terminals in EBNF notation
        self.over_excluded = False  # a loose built-in inside B of A - B ruled something out

    def add(self, state: int, terminal: str):
        self.tried.setdefault(state >> WAY_BITS, {}).setdefault(state & LOOSE, {})[terminal] = None


@dataclass
class NameProbe:
    """Which name built-ins of a grammar take the token at `index`: `tried` collects them (by id), `only` lets one of
    them take it."""
    index: int
    only: int | None = None
    tried: dict[int, tuple] = field(default_factory=dict)


def name_leaves(grammar: Grammar, start: str, tokens: list[Tok], index: int, reserved: set[str] | None = None,
                engine_keywords: set[str] | None = None) -> dict[int, tuple]:
    """The name built-ins ('ref', name[, role]), by id, that can stand for the token at `index` in a statement the
    grammar takes."""
    probe = NameProbe(index)
    matches(grammar, start, tokens[:index + 1], reserved, engine_keywords, None, probe)
    out = {}
    for key, node in probe.tried.items():
        toks = list(tokens)
        if node[1] != "word":  # not the word as a keyword
            toks[index] = replace(toks[index], kind="qident")
        if matches(grammar, start, toks, reserved, engine_keywords, None, NameProbe(index, key)):
            out[key] = node
    return out


def matches(grammar: Grammar, start: str, tokens: list[Tok], reserved: set[str] | None = None,
            engine_keywords: set[str] | None = None, trace: Trace | None = None, probe: NameProbe | None = None) -> bool:
    """reserved: the engine's reserved words; when given, only grammar keywords in it are not names.
    engine_keywords: every keyword of the engine (complete keyword list), for plain_identifier.

    Every node maps a start position to the set of end positions it can reach. The evaluation runs on an
    explicit stack (one generator per pending node) instead of Python recursion, so nesting depth is bounded
    by memory, not by the interpreter's recursion limit. A rule that reaches itself at the same position
    (left recursion) never terminates and raises GrammarError.

    Rules are only evaluated where the tokens before match, so the furthest position a terminal was tried at is the
    first token the grammar cannot take. With a trace, a position is `2 * index + way`: the ways through a loose
    built-in are kept apart from the others."""
    shift = WAY_BITS if trace is not None else 0
    loose = LOOSE if trace is not None else 0
    step = 1 << shift
    watched = trace.at if trace is not None else None
    quiet = 0  # > 0 inside B of A - B: what is tried there is not expected
    grammar = grammar.with_roles()
    all_keywords = grammar.keywords()
    keywords = all_keywords & reserved if reserved is not None else all_keywords
    toks = tuple(tokens)
    fold = (lambda w: w) if grammar.case_sensitive else str.upper
    memo: dict[tuple[str, int, int], frozenset] = {}  # (rule, start, quiet) -> ends
    active: set[tuple[str, int, int]] = set()  # rules being evaluated

    def builtin(name, state) -> frozenset:
        pos = state >> shift
        if pos >= len(toks):
            return frozenset()
        t = toks[pos]
        if name == "identifier":
            ok = t.kind == "qident" or (t.kind == "word" and fold(t.text) not in keywords)
            return frozenset({state + step}) if ok else frozenset()
        if name == "unreserved_identifier":
            excluded = keywords | (reserved or set())
            ok = t.kind == "qident" or (t.kind == "word" and fold(t.text) not in excluded)
            return frozenset({state + step}) if ok else frozenset()
        if name == "plain_identifier":
            excluded = keywords | (reserved or set()) | (engine_keywords or set())
            ok = t.kind == "qident" or (t.kind == "word" and fold(t.text) not in excluded)
            return frozenset({state + step}) if ok else frozenset()
        if name == "word":
            ok = t.kind == "word" and fold(t.text) not in all_keywords
            return frozenset({state + step}) if ok else frozenset()
        if name == "label":
            return frozenset({state + step}) if t.kind in ("word", "qident") else frozenset()
        if name == "operator":
            return frozenset({state + step}) if t.sub == "operator" else frozenset()
        if name == "string_literal":
            return frozenset({state + step}) if t.kind == "string" else frozenset()
        if name == "text_string":
            return frozenset({state + step}) if t.kind == "string" and t.sub in TEXT_STRING_KINDS else frozenset()
        if name == "integer":
            return frozenset({state + step}) if t.kind == "number" and t.text.isdigit() else frozenset()
        if name == "number":
            return frozenset({state + step}) if t.kind == "number" else frozenset()
        if name == "token":
            ok = t.kind != "punct" or t.text not in ("(", ")", ",", ";", "[", "]")
            return frozenset({state + step | loose}) if ok else frozenset()
        if name in ("expression", "tokens"):
            commas = name == "tokens"
            ends, depth = set(), 0
            for j in range(pos, len(toks)):
                tj = toks[j]
                if tj == Tok("punct", "("):
                    depth += 1
                elif tj == Tok("punct", ")"):
                    if depth == 0:
                        break
                    depth -= 1
                elif tj == Tok("punct", ",") and depth == 0 and not commas:
                    break
                if depth == 0 and tj != Tok("punct", ","):
                    ends.add((j + 1) << shift | loose)
            if depth and trace is not None and not quiet:  # ends inside parentheses
                trace.add(len(toks) << shift | loose, "')'")
            return frozenset(ends)
        raise GrammarError(f"unknown rule '{name}'")

    def leaf(n, pos) -> frozenset | None:
        """The ends of a node that needs no sub-evaluation (terminals, built-in or memoised rules), else None."""
        kind = n[0]
        if kind in ("kw", "punct"):
            i = pos >> shift
            if trace is not None and not quiet and (watched is None or watched == i):
                trace.add(pos, to_ebnf(n))
            if i >= len(toks):
                return frozenset()
            t = toks[i]
            ok = (t.kind == "word" and fold(t.text) == n[1]) if kind == "kw" else (t.kind == "punct" and t.text == n[1])
            return frozenset({pos + step}) if ok else frozenset()
        if kind == "ref":
            name = n[1]
            if name not in grammar.rules:
                if probe is not None and not quiet and name in NAMES and pos >> shift == probe.index:
                    probe.tried[id(n)] = n
                    if probe.only is not None and probe.only != id(n):
                        return frozenset()
                key = (name, pos, quiet)
                if trace is not None and not quiet and (watched is None or watched == pos >> shift):
                    trace.add(pos, to_ebnf(n))
                if key not in memo:
                    memo[key] = builtin(name, pos)
                return memo[key]
            return memo.get((name, pos, quiet))
        if kind == "ver":
            raise GrammarError("unfiltered version annotation; call for_version() first")
        return None

    def node(n, pos):
        """Generator: yields (child, start) for every sub-node to evaluate, receives its ends, returns the ends."""
        nonlocal quiet
        kind = n[0]
        if kind == "ref":
            key = (n[1], pos, quiet)
            if key in active:
                raise GrammarError(f"rule '{n[1]}' is left-recursive")
            active.add(key)
            ends = yield grammar.rules[n[1]], pos
            active.discard(key)
            memo[key] = ends
            return ends
        if kind == "seq":
            cur = frozenset({pos})
            for child in n[1]:
                nxt = set()
                for p in cur:
                    nxt |= yield child, p
                cur = frozenset(nxt)
                if not cur:
                    break
            return cur
        if kind == "alt":
            out = set()
            for c in n[1]:
                out |= yield c, pos
            return frozenset(out)
        if kind == "opt":
            return frozenset({pos}) | (yield n[1], pos)
        if kind in ("star", "plus"):
            seen = set() if kind == "plus" else {pos}
            frontier = {pos}
            while frontier:
                nxt = set()
                for p in frontier:
                    nxt |= yield n[1], p
                nxt -= seen
                nxt.discard(pos) if kind == "star" else None
                seen |= nxt
                frontier = nxt
            return frozenset(seen)
        if kind == "minus":
            base = yield n[1], pos
            if not base:
                return base
            quiet += 1
            excluded = yield n[2], pos
            quiet -= 1
            if trace is None:
                return base - excluded
            gone = {e >> shift for e in excluded}
            sure = {e >> shift for e in excluded if not e & LOOSE}
            if any(e >> shift in gone - sure for e in base):
                trace.over_excluded = True
            return frozenset(e for e in base if e >> shift not in gone)
        raise GrammarError(f"bad node {n!r}")

    def evaluate(n, pos) -> frozenset:
        """Runs the node generators on an explicit stack; terminals and known rule results skip the stack."""
        ends = leaf(n, pos)
        if ends is not None:
            return ends
        stack = [node(n, pos)]
        value = None
        while stack:
            try:
                child, p = stack[-1].send(value)
            except StopIteration as done:
                stack.pop()
                value = done.value
                continue
            value = leaf(child, p)
            if value is None:
                stack.append(node(child, p))
        return value

    ends = evaluate(("ref", start), 0)
    if trace is not None:
        for e in ends:
            trace.add(e, END)
    return any(e >> shift == len(toks) for e in ends)


END = "end"  # among the expected tokens: the statement can end there


def in_order(expected: set[str]) -> list[str]:
    """Built-ins, then quoted tokens, each by code point, then `end`."""
    return sorted(expected, key=lambda x: (x == END, x[0] == "'", x))


@dataclass
class Failure:
    """Where the grammar stops: `index` of the token it cannot take (len(tokens): the input ends too early)."""
    index: int
    expected: list[str]  # EBNF notation: 'FROM' in quotes, a built-in by its name, `end`
    loose: bool  # a loose built-in took part of the way there
    qualifier: bool = False  # the token is a reserved word that can only be the qualifier of a name here


def failure(grammar: Grammar, start: str, tokens: list[Tok], reserved: set[str] | None = None,
            engine_keywords: set[str] | None = None) -> Failure | None:
    """None when the tokens match, else the first token the grammar cannot take."""
    trace = Trace()
    if matches(grammar, start, tokens, reserved, engine_keywords, trace):
        return None
    at = max(trace.tried, default=0)

    def expected_at(p: int) -> set[str]:
        return {t for tried in trace.tried.get(p, {}).values() for t in tried}

    # a reserved word taken only as the qualifier of a name (DROP TABLE left: label '.' ...): the error is the word
    qualifier = at - 1 in trace.tried and _only_qualifier(expected_at(at), tokens, at, reserved)
    at -= qualifier
    return Failure(at, in_order(expected_at(at)), any(w & LOOSE for w in trace.tried.get(at, ())) or trace.over_excluded, qualifier)


def _only_qualifier(expected: set[str], tokens: list[Tok], at: int, reserved: set[str] | None) -> bool:
    """Only '.' fits at `at`, after an unquoted reserved word that no dot precedes."""
    return expected == {"'.'"} and at > 0 and tokens[at - 1].kind == "word" \
        and tokens[at - 1].text.upper() in (reserved or ()) and not (at > 1 and tokens[at - 2].text == ".")


def expected_next(grammar: Grammar, start: str, tokens: list[Tok], reserved: set[str] | None = None,
                  engine_keywords: set[str] | None = None) -> tuple[list[str], bool] | None:
    """What can come after the tokens (also `end`), and whether a loose built-in took part of the way; None when the
    grammar does not take them, or only with a reserved word at the end as the qualifier of a name (SELECT a, FROM)."""
    trace = Trace(len(tokens))
    matches(grammar, start, tokens, reserved, engine_keywords, trace)
    ways = trace.tried.get(len(tokens))
    if not ways:
        return None
    expected = {t for tried in ways.values() for t in tried}
    if _only_qualifier(expected, tokens, len(tokens), reserved):
        return None
    return in_order(expected), any(w & LOOSE for w in ways) or trace.over_excluded
