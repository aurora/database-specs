"""Argument syntax of calls with their own grammar (README, "Functions", "Forms").

A form is written as text, e.g. `TRIM([{BOTH|LEADING|TRAILING}] [<remstr>] FROM <str>)`, and parsed into parts:

- `WORD` (letters, digits, `_`): a keyword, `{"keyword": "FROM"}`
- `,` `:` `*` `=`: punctuation, `{"punct": ","}`
- `<name>` / `<name:slot>`: a parameter, `{"param": "str", "slot": "expression"}`; slots: expression (default),
  type, keyword (one word of the form's `values`), name (a new name), list (expressions with commas: ORDER BY a, b),
  unknown (text the rules do not describe: options, character set names)
- `[ ... ]` optional, `{ a | b }` a choice, `( ... )` a parenthesised group (one unit, contents not matched),
  `item...` the item one or more times (after an optional item: zero or more)

The whole form is `NAME(...)` (parentheses required), `NAME` (none: CURRENT_DATE) or `NAME[(...)]` (optional).
`candidates` matches the call's arguments before the cursor against a form and says what may come at the cursor.
"""
from __future__ import annotations

import re

# keywords of a form that are also values in an expression: they do not end a parameter (JSON_ARRAY(NULL, ...))
EXPRESSION_WORDS = {"NULL", "TRUE", "FALSE", "UNKNOWN", "NOT"}
SLOTS = ("expression", "type", "keyword", "name", "list", "unknown")
_TOKEN = re.compile(r"\s*(?:(\.\.\.)|(<[A-Za-z_][A-Za-z0-9_]*(?::[a-z]+)?>)|([A-Za-z_][A-Za-z0-9_]*)|([\[\]{}|(),:*=]))")


class FormError(ValueError):
    pass


def _lex(text: str) -> list[str]:
    out, i = [], 0
    while i < len(text):
        if text[i:].strip() == "":
            break
        m = _TOKEN.match(text, i)
        if not m:
            raise FormError(f"cannot read {text[i:]!r}")
        out.append(next(g for g in m.groups() if g))
        i = m.end()
    return out


def parse(text: str) -> dict:
    """{name, parens: required | none | optional, parts}."""
    toks = _lex(text)
    if not toks or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", toks[0]):
        raise FormError("a form starts with the function name")
    name, rest = toks[0], toks[1:]
    if not rest:
        return {"name": name, "parens": "none", "parts": []}
    if rest[0] == "(" and rest[-1] == ")":
        parens, inner = "required", rest[1:-1]
    elif rest[:2] == ["[", "("] and rest[-2:] == [")", "]"]:
        parens, inner = "optional", rest[2:-2]
    else:
        raise FormError("the arguments must be (...) or [(...)]")
    parts, pos = _seq(inner, 0, ())
    if pos != len(inner):
        raise FormError(f"unexpected {inner[pos]!r}")
    return {"name": name, "parens": parens, "parts": parts}


def _seq(toks, i, stop):
    parts = []
    while i < len(toks) and toks[i] not in stop:
        part, i = _atom(toks, i)
        if i < len(toks) and toks[i] == "...":
            part, i = {"repeat": part}, i + 1
        parts.append(part)
    return parts, i


def _atom(toks, i):
    t = toks[i]
    if t == "[":
        seq, j = _seq(toks, i + 1, ("]",))
        if j >= len(toks):
            raise FormError("unclosed [")
        return {"optional": seq}, j + 1
    if t == "{":
        alts, j = [], i + 1
        while True:
            seq, j = _seq(toks, j, ("|", "}"))
            alts.append(seq)
            if j >= len(toks):
                raise FormError("unclosed {")
            if toks[j] == "}":
                break
            j += 1
        if len(alts) < 2:
            raise FormError("a choice needs two alternatives")
        return {"choice": alts}, j + 1
    if t == "(":
        seq, j = _seq(toks, i + 1, (")",))
        if j >= len(toks):
            raise FormError("unclosed (")
        return {"group": seq}, j + 1
    if t.startswith("<"):
        name, _, slot = t[1:-1].partition(":")
        slot = slot or "expression"
        if slot not in SLOTS:
            raise FormError(f"unknown slot {slot!r}")
        return {"param": name, "slot": slot}, i + 1
    if t in (",", ":", "*", "="):
        return {"punct": t}, i + 1
    if t in ("]", "}", "|", ")", "..."):
        raise FormError(f"unexpected {t!r}")
    return {"keyword": t.upper()}, i + 1


def walk(parts):
    """Every part, depth first."""
    for p in parts:
        yield p
        for key in ("optional", "group"):
            if key in p:
                yield from walk(p[key])
        if "choice" in p:
            for alt in p["choice"]:
                yield from walk(alt)
        if "repeat" in p:
            yield from walk([p["repeat"]])


def params(form: dict) -> list[dict]:
    return [p for p in walk(form["parts"]) if "param" in p]


def keywords(form: dict) -> set[str]:
    return {p["keyword"] for p in walk(form["parts"]) if "keyword" in p}


def _first(parts) -> tuple[set[str], bool]:
    """Keywords a sequence of parts can start with, and whether it can be empty."""
    out: set[str] = set()
    for p in parts:
        f, empty = _first_of(p)
        out |= f
        if not empty:
            return out, False
    return out, True


def _first_of(p) -> tuple[set[str], bool]:
    if "keyword" in p:
        return {p["keyword"]}, False
    if "optional" in p:
        return _first(p["optional"])[0], True
    if "choice" in p:
        firsts = [_first(alt) for alt in p["choice"]]
        return set().union(*(f for f, _ in firsts)), any(e for _, e in firsts)
    if "repeat" in p:
        return _first_of(p["repeat"])
    return set(), False


def follow_sets(form: dict) -> dict[int, set[str]]:
    """id(parameter part) -> the keywords that may come right after it: a parameter ends only at one of them."""
    out: dict[int, set[str]] = {}

    def walk_seq(parts, follow):
        for i, p in enumerate(parts):
            rest, empty = _first(parts[i + 1:])
            f = rest | (follow if empty else set())
            if "param" in p:
                out[id(p)] = f
            elif "optional" in p:
                walk_seq(p["optional"], f)
            elif "choice" in p:
                for alt in p["choice"]:
                    walk_seq(alt, f)
            elif "repeat" in p:
                walk_seq([p["repeat"]], f | _first_of(p["repeat"])[0])
    walk_seq(form["parts"], set())
    return out


def candidates(form: dict, units: list[tuple[str, str]], values: dict | None = None,
               also_stop: set[str] | None = None) -> list[tuple]:
    """What may come at the cursor after `units` (the call's arguments before it, one unit per token at the call's
    level, a parenthesised group as one ("group", "")): ("param", part, "start" | "continue"), ("keyword", word),
    ("punct", text). Empty when the units do not fit the form. A parameter ends at a keyword that may follow it in
    the form (an expression at any keyword of the form, a list or opaque text only at one that may follow it) and at
    `also_stop` (keywords of the function's other forms); NULL, TRUE, ... are values."""
    values = values or {}
    follows = follow_sets(form)
    every = keywords(form)
    extra = set(also_stop or ())
    n = len(units)
    out: list[tuple] = []

    def note(c):
        if c not in out:
            out.append(c)

    def seq(parts, i, k):
        if i == len(parts):
            yield k
            return
        for k2 in item(parts[i], k):
            yield from seq(parts, i + 1, k2)

    def item(p, k):
        if "keyword" in p:
            if k == n:
                note(("keyword", p["keyword"]))
            elif units[k] == ("word", p["keyword"]):
                yield k + 1
        elif "punct" in p:
            if k == n:
                note(("punct", p["punct"]))
            elif units[k] == ("punct", p["punct"]):
                yield k + 1
        elif "group" in p:
            if k == n:
                note(("punct", "("))
            elif units[k][0] == "group":
                yield k + 1
        elif "param" in p:
            if k == n:
                note(("param", p["param"], "start"))
                return
            if p["slot"] == "keyword":
                allowed = {v.upper() for v in values.get(p["param"], [])}
                if units[k][0] == "word" and (not allowed or units[k][1] in allowed):
                    yield k + 1
                return
            # an expression ends at any keyword of the form; a list or opaque text only at one that may follow it
            # (PASSING 1 AS x: AS belongs to the list)
            own = follows.get(id(p), set()) if p["slot"] in ("list", "unknown") else every
            stop = (own | extra) - EXPRESSION_WORDS
            for m in range(k + 1, n + 1):
                u = units[m - 1]
                if u[0] == "word" and u[1] in stop:
                    return
                if u == ("punct", ",") and p["slot"] not in ("list", "unknown"):
                    return
                if m == n:
                    note(("param", p["param"], "continue"))
                yield m
        elif "optional" in p:
            yield from seq(p["optional"], 0, k)
            yield k
        elif "choice" in p:
            for alt in p["choice"]:
                yield from seq(alt, 0, k)
        elif "repeat" in p:
            seen = set()

            def more(k1):
                for k2 in item(p["repeat"], k1):
                    if k2 not in seen:
                        seen.add(k2)
                        yield k2
                        if k2 > k1:
                            yield from more(k2)
            yield from more(k)

    for k in seq(form["parts"], 0, 0):
        if k == n:
            note(("punct", ")"))
    return out


def param_parts(form: dict) -> dict[str, dict]:
    return {p["param"]: p for p in params(form)}
