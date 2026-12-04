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
    comments  /* ... */ are ignored, except version annotations:
              /* @since 8.0.13 */  /* @until 10.6 */  /* @since 10.2 @until 11 */
              which apply to the single item that follows (wrap sequences in parens).

Built-in terminals (not defined in grammar files):
    identifier      unquoted word that is not a keyword of this grammar, or a quoted identifier;
                    with the engine's reserved-word list only the grammar keywords that the engine
                    reserves are excluded (non-reserved keywords such as KEY or DATA are names too)
    word            unquoted word that is not a keyword of this grammar at all (function and option
                    names in slots where a grammar keyword means something else)
                    "keyword of this grammar" counts the keywords of every version, also those whose
                    annotation excludes them for the version checked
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
    ("kw", text) ("punct", text) ("ref", name) ("ver", {"since"/"until"}, node) ("minus", node, node)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .specs import in_range

BUILTINS = ("identifier", "unreserved_identifier", "word", "string_literal", "text_string", "integer", "number",
            "expression", "tokens", "token")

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
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>[()|?*+-])
    """,
    re.S | re.X,
)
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

    def for_version(self, version: str) -> "Grammar":
        return Grammar({k: normalize(filter_version(v, version) or ("seq", [])) for k, v in self.rules.items()},
                       self.order, frozenset(self.keywords()))


def parse_grammar(text: str) -> Grammar:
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
            node = ("kw", text.upper()) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text) else ("punct", text)
            i += 1
        elif kind == "name":
            node = ("ref", val)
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
        rules[name] = parse_alt()
        order.append(name)
    return Grammar(rules, order)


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
        return node[1]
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


_PUNCT2 = ("<=", ">=", "<>", "!=", "::", "||", "->", "<<", ">>")


def _active(entry: dict) -> bool:
    """Quote rule applies with default session settings."""
    if "prefix" in entry:
        return False
    when = entry.get("when")
    return when is None or when.get("effect") == "disables"


DEFAULT_WORD = r"[A-Za-z_][A-Za-z0-9_$]*"


def _prefix_matches(q: dict, word: str) -> bool:
    prefix = q["prefix"]
    if prefix == "_":  # character set introducer: _utf8mb4'x'
        return len(word) > 1 and word.startswith("_")
    if q.get("prefix_case_insensitive"):
        return word.upper() == prefix.upper()
    return word == prefix


def tokenize(sql: str, lexical: dict, word_pattern: str | None = None) -> list[Tok]:
    """word_pattern overrides what a bare word is (e.g. for languages embedded in strings)."""
    word_re = re.compile(word_pattern or DEFAULT_WORD)
    ident_quotes = [q for q in lexical["identifiers"]["quotes"] if _active(q)]
    string_quotes = [q for q in lexical["strings"] if _active(q) and q.get("kind") == "string"]
    prefixed = [q for q in lexical["strings"] if "prefix" in q and q["open"] == "'"]
    # prefixes that are not words (U&'x')
    symbol_prefixed = [q for q in prefixed if not re.fullmatch(DEFAULT_WORD, q["prefix"])]
    dollar = any(_active(q) and q["open"].startswith("$") for q in lexical["strings"])
    dollar_re = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")
    # T-SQL: #temp / ##global names are single words
    hash_words = "#" in lexical["identifiers"].get("unquoted_pattern", "").split("]")[0]
    line_comments = [c["open"].strip() for c in lexical["comments"] if c["kind"] == "line"]
    out: list[Tok] = []
    i, n = 0, len(sql)

    def read_quoted(q):
        nonlocal i
        close = q["close"]
        esc = q.get("escape", [])
        j = i + len(q["open"])
        buf = []
        while j < n:
            ch = sql[j]
            if ch == "\\" and "backslash" in esc and j + 1 < n:
                buf.append(sql[j + 1])
                j += 2
                continue
            if sql.startswith(close, j):
                if "double" in esc and sql.startswith(close, j + len(close)):
                    buf.append(close)
                    j += 2 * len(close)
                    continue
                i = j + len(close)
                return "".join(buf)
            buf.append(ch)
            j += 1
        raise ValueError("unterminated quoted token")

    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if any(sql.startswith(lc, i) for lc in line_comments):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == "\\" and i + 1 < n:  # an escaped character outside quotes (\" in a MATCH() query) never opens a quote
            out += [Tok("punct", ch), Tok("punct", sql[i + 1])]
            i += 2
            continue
        q = next((q for q in ident_quotes if sql.startswith(q["open"], i)), None)
        if q:
            out.append(Tok("qident", read_quoted(q)))
            continue
        q = next((q for q in string_quotes if sql.startswith(q["open"], i)), None)
        if q:
            text = read_quoted(q)
            # continuation: literals separated by whitespace with a newline are one literal
            while q.get("continuation") == "newline":
                m = re.compile(r"\s*").match(sql, i)
                if "\n" not in m.group(0) or not sql.startswith(q["open"], m.end()):
                    break
                i = m.end()
                text += read_quoted(q)
            out.append(Tok("string", text, q.get("kind", "string")))
            continue
        q = next((q for q in symbol_prefixed if sql[i:i + len(q["prefix"])].upper() == q["prefix"].upper()
                  and sql.startswith("'", i + len(q["prefix"]))), None)
        if q:
            i += len(q["prefix"])
            out.append(Tok("string", read_quoted(q), q.get("kind", "")))
            continue
        if dollar and ch == "$":
            m = dollar_re.match(sql, i)
            if m:
                j = sql.find(m.group(0), m.end())
                if j < 0:
                    raise ValueError("unterminated dollar-quoted string")
                out.append(Tok("string", sql[m.end():j], "dollar-quoted"))
                i = j + len(m.group(0))
                continue
        m = word_re.match(sql, i)
        if m and m.end() > i:
            word = m.group(0)
            if m.end() < n and sql[m.end()] == "'":
                q = next((q for q in prefixed if _prefix_matches(q, word)), None)
                if q:
                    i = m.end()
                    out.append(Tok("string", read_quoted(q), q.get("kind", "")))
                    continue
            out.append(Tok("word", word))
            i = m.end()
            continue
        if hash_words and ch == "#":
            m = re.compile(r"##?" + (word_pattern or DEFAULT_WORD)).match(sql, i)
            if m:
                out.append(Tok("word", m.group(0)))
                i = m.end()
                continue
        m = re.match(r"0[xX][0-9A-Fa-f]+|(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", sql[i:])
        if m:
            out.append(Tok("number", m.group(0)))
            i += m.end()
            continue
        two = sql[i:i + 2]
        if two in _PUNCT2:
            out.append(Tok("punct", two))
            i += 2
            continue
        out.append(Tok("punct", ch))
        i += 1
    while out and out[-1] == Tok("punct", ";"):
        out.pop()
    return out


# --- matching ---------------------------------------------------------------

def matches(grammar: Grammar, start: str, tokens: list[Tok], reserved: set[str] | None = None) -> bool:
    """reserved: the engine's reserved words; when given, only grammar keywords in it are not names."""
    all_keywords = grammar.keywords()
    keywords = all_keywords & reserved if reserved is not None else all_keywords
    toks = tuple(tokens)

    @lru_cache(maxsize=None)
    def rule(name: str, pos: int) -> frozenset:
        if name in grammar.rules:
            return node(grammar.rules[name], pos)
        return builtin(name, pos)

    def builtin(name, pos) -> frozenset:
        if pos >= len(toks):
            return frozenset()
        t = toks[pos]
        if name == "identifier":
            ok = t.kind == "qident" or (t.kind == "word" and t.text.upper() not in keywords)
            return frozenset({pos + 1}) if ok else frozenset()
        if name == "unreserved_identifier":
            excluded = keywords | (reserved or set())
            ok = t.kind == "qident" or (t.kind == "word" and t.text.upper() not in excluded)
            return frozenset({pos + 1}) if ok else frozenset()
        if name == "word":
            ok = t.kind == "word" and t.text.upper() not in all_keywords
            return frozenset({pos + 1}) if ok else frozenset()
        if name == "string_literal":
            return frozenset({pos + 1}) if t.kind == "string" else frozenset()
        if name == "text_string":
            return frozenset({pos + 1}) if t.kind == "string" and t.sub in TEXT_STRING_KINDS else frozenset()
        if name == "integer":
            return frozenset({pos + 1}) if t.kind == "number" and t.text.isdigit() else frozenset()
        if name == "number":
            return frozenset({pos + 1}) if t.kind == "number" else frozenset()
        if name == "token":
            ok = t.kind != "punct" or t.text not in ("(", ")", ",", ";", "[", "]")
            return frozenset({pos + 1}) if ok else frozenset()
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
                    ends.add(j + 1)
            return frozenset(ends)
        raise GrammarError(f"unknown rule '{name}'")

    def node(n, pos) -> frozenset:
        kind = n[0]
        if kind == "kw":
            ok = pos < len(toks) and toks[pos].kind == "word" and toks[pos].text.upper() == n[1]
            return frozenset({pos + 1}) if ok else frozenset()
        if kind == "punct":
            ok = pos < len(toks) and toks[pos] == Tok("punct", n[1])
            return frozenset({pos + 1}) if ok else frozenset()
        if kind == "ref":
            return rule(n[1], pos)
        if kind == "seq":
            cur = frozenset({pos})
            for child in n[1]:
                cur = frozenset(e for p in cur for e in node(child, p))
                if not cur:
                    break
            return cur
        if kind == "alt":
            return frozenset(e for c in n[1] for e in node(c, pos))
        if kind == "opt":
            return frozenset({pos}) | node(n[1], pos)
        if kind in ("star", "plus"):
            seen = set() if kind == "plus" else {pos}
            frontier = {pos}
            while frontier:
                nxt = {e for p in frontier for e in node(n[1], p)} - seen
                nxt.discard(pos) if kind == "star" else None
                seen |= nxt
                frontier = nxt
            return frozenset(seen)
        if kind == "minus":
            base = node(n[1], pos)
            return base - node(n[2], pos) if base else base
        if kind == "ver":
            raise GrammarError("unfiltered version annotation; call for_version() first")
        raise GrammarError(f"bad node {n!r}")

    return len(toks) in rule(start, 0)
