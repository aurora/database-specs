"""Server errors (README, "Server errors"): where in the statement the server says the error is.

`locate` is the reference: it turns an error the server sent for a statement (code, message, the protocol's position or
line fields) into a range of that statement, with the `location` rules of errors/<engine>.yaml. Offsets here are
string indices; `to_bytes` converts them to the UTF-8 byte offsets of the bundle.
"""
from __future__ import annotations

import re

from .lexer import lexer_for
from .specs import Specs, in_range

OPEN, CLOSE = "«", "»"  # « » mark the expected range in tests/errors cases
KINDS = ("near-text", "near-token", "position", "end", "unterminated", "none")
SKIP = {"whitespace", "comment", "executable-open", "executable-close"}


def rules_for(specs: Specs, engine: str, version: str) -> list[dict]:
    doc = next((d for d in specs.docs["errors"].values() if d["engine"] == engine), None)
    return [r for r in (doc or {}).get("location", []) if in_range(version, r)]


def _code_matches(rule: dict, code) -> bool:
    codes = rule.get("codes")
    return codes is None or (code is not None and str(code) in {str(c) for c in codes})


def _significant(specs, engine, version, sql):
    return [t for t in lexer_for(specs, engine, version).tokens(sql) if t.kind not in SKIP]


def _line_starts(sql: str) -> list[int]:
    return [0] + [m.end() for m in re.finditer(r"\r\n|\n|\r", sql)]


def _line_of(starts: list[int], offset: int) -> int:
    lo = 0
    for i, s in enumerate(starts):
        if s <= offset:
            lo = i
    return lo + 1


def _on_line(sql, toks, line, rule):
    """Tokens on `line`; lines count from the statement's start, or (lines_from: first-non-space) from the line of its
    first character that is not white space."""
    starts = _line_starts(sql)
    base = 0
    if rule.get("lines_from") == "first-non-space":
        m = re.search(r"[^ \t\r\n]", sql)
        base = _line_of(starts, m.start()) - 1 if m else 0
    return [t for t in toks if _line_of(starts, t.start) == line + base]


def _end(toks) -> tuple[int, int]:
    end = toks[-1].end if toks else 0
    return end, end


def _near_text(sql, toks, text, line, rule):
    if text == "":
        return _end(toks)
    # the text from the error on to the end of the statement: at most one token start gives exactly that
    whole = [t for t in toks if sql[t.start:].rstrip() == text.rstrip()]
    if len(whole) == 1:
        return whole[0].start, whole[0].end
    # a cut text (MySQL: 80 bytes, possibly in the middle of a character; MariaDB adds an ellipsis)
    tries = [text]
    if rule.get("ellipsis") and text.endswith(rule["ellipsis"]):
        tries.append(text[:-len(rule["ellipsis"])])
    tries.append(tries[-1][:-1])
    for t in tries:
        if not t:
            break
        found = [k for k in toks if sql.startswith(t, k.start)]
        if line is not None:
            found = [k for k in found if k in _on_line(sql, toks, line, rule)]
        if len(found) == 1:
            return found[0].start, found[0].end
        if found:
            return None
    return None


def _near_token(sql, toks, text, line, rule):
    if line is not None:
        toks = _on_line(sql, toks, line, rule)
    for same in (lambda t: sql[t.start:t.end] == text,
                 lambda t: t.value == text and t.kind == "identifier",
                 lambda t: sql[t.start:t.end].upper() == text.upper()):
        found = [t for t in toks if same(t)]
        if len(found) == 1:
            return found[0].start, found[0].end
        if found:
            return None
    return None


def _position(sql, toks, position):
    """A 1-based character offset: the token at it, the next one after white space, or the end."""
    i = position - 1
    for t in toks:
        if t.end > i:
            return t.start, t.end
    return _end(toks)


def locate(specs: Specs, engine: str, version: str, sql: str, code, message: str,
           fields: dict | None = None) -> dict | None:
    """{start, end, rule} (string indices): the first rule that applies and gives a range; {rule} alone for a `none`
    rule (the message has no location); None when no rule gives a range."""
    fields = fields or {}
    toks = None
    for rule in rules_for(specs, engine, version):
        if not _code_matches(rule, code):
            continue
        m = None
        if "pattern" in rule:
            m = re.search(rule["pattern"], message or "")
            if not m:
                continue
        kind = rule["kind"]
        if kind == "none":
            return {"rule": rule["id"]}
        line = None
        if rule.get("line") == "group" and m and m.lastindex and m.lastindex >= 2 and m.group(2):
            line = int(m.group(2))
        elif rule.get("line") == "field":
            line = fields.get("line")
        if toks is None:
            toks = _significant(specs, engine, version, sql)
        rng = None
        if kind == "position":
            if fields.get("position") is None:
                continue
            rng = _position(sql, toks, int(fields["position"]))
        elif kind == "end":
            rng = _end(toks)
        elif kind == "unterminated":
            found = [t for t in toks if t.unterminated]
            rng = (found[-1].start, found[-1].end) if found else None
        elif kind == "near-text":
            rng = _near_text(sql, toks, m.group(1), line, rule)
        elif kind == "near-token":
            rng = _near_token(sql, toks, m.group(1), line, rule)
        if rng is not None:
            return {"start": rng[0], "end": rng[1], "rule": rule["id"]}
    return None


def to_bytes(sql: str, offset: int) -> int:
    return len(sql[:offset].encode("utf-8"))


def parse_case(marked: str) -> tuple[str, tuple[int, int] | None]:
    """The statement without « », and the range they mark (None without marks)."""
    if OPEN not in marked:
        return marked, None
    a = marked.index(OPEN)
    b = marked.index(CLOSE)
    return marked[:a] + marked[a + 1:b] + marked[b + 1:], (a, b - 1)


def mark(sql: str, rng: tuple[int, int] | None) -> str:
    if rng is None:
        return sql
    a, b = rng
    return sql[:a] + OPEN + sql[a:b] + CLOSE + sql[b:]


def case_applies(case: dict, engine: str, version: str) -> bool:
    rng = case.get("engines")
    return rng is None or (engine in rng and in_range(version, rng[engine]))
