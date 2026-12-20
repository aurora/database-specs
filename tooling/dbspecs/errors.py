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
SPACE = " \t\n\v\f\r"  # white space as the rules mean it: ASCII only (README, "Server errors")
NAME_KINDS = {"identifier", "word"}
MAX_CUT_CHARS = 3  # a cut inside a character leaves up to three replacement characters (MySQL 8: one per byte)


def rules_for(specs: Specs, engine: str, version: str) -> list[dict]:
    doc = next((d for d in specs.docs["errors"].values() if d["engine"] == engine), None)
    return [r for r in (doc or {}).get("location", []) if in_range(version, r)]


def _code_matches(rule: dict, code) -> bool:
    codes = rule.get("codes")
    return codes is None or (code is not None and str(code) in {str(c) for c in codes})


def _line_starts(sql: str) -> list[int]:
    """Lines end at LF only: SQL Server and MySQL count a lone CR as no line break (CRLF counts once)."""
    return [0] + [m.end() for m in re.finditer(r"\n", sql)]


def _line_of(starts: list[int], offset: int) -> int:
    line = 0
    for i, s in enumerate(starts):
        if s <= offset:
            line = i
    return line + 1


def _on_line(sql, toks, line, rule):
    """Tokens on `line`; lines count from the statement's start, or (lines_from: first-non-space) from the line of its
    first character that is not white space."""
    starts = _line_starts(sql)
    base = 0
    if rule.get("lines_from") == "first-non-space":
        m = re.search(r"[^ \t\n\v\f\r]", sql)
        base = _line_of(starts, m.start()) - 1 if m else 0
    return [t for t in toks if _line_of(starts, t.start) == line + base]


def _end(toks) -> tuple[int, int]:
    end = toks[-1].end if toks else 0
    return end, end


def _unique(found):
    return (found[0].start, found[0].end) if len(found) == 1 else None


def _near_text(sql, toks, text, line, rule):
    if text == "":
        return _end(toks)
    if line is not None:
        toks = _on_line(sql, toks, line, rule)
    strip = SPACE + rule.get("trailing", "")
    # the text from the error on to the end of the statement: at most one token start gives exactly that
    whole = [t for t in toks if sql[t.start:].rstrip(strip) == text.rstrip(strip)]
    if whole:
        return _unique(whole)
    # a cut text only (MySQL: after `cut_after_bytes`, possibly inside a character; MariaDB: ends with the ellipsis):
    # the one token where the text starts, retried without up to three characters a cut inside a character leaves
    ellipsis = rule.get("ellipsis")
    if ellipsis and text.endswith(ellipsis):
        text = text[:-len(ellipsis)]
    elif not ("cut_after_bytes" in rule and len(text.encode("utf-8")) >= rule["cut_after_bytes"] - MAX_CUT_CHARS):
        return None
    for drop in range(MAX_CUT_CHARS + 1):
        t = text[:len(text) - drop]
        if not t:
            break
        found = [k for k in toks if sql.startswith(t, k.start)]
        if found:
            return _unique(found)
    return None


def _part(sql, tok) -> str:
    return tok.value if tok.kind == "identifier" and tok.value is not None else sql[tok.start:tok.end]


def _name_runs(sql, toks):
    """Every qualified name of the statement that is not part of a longer one: (first token, last token, its parts
    joined with dots, quoted parts by their value)."""
    runs, i, n = [], 0, len(toks)
    while i < n:
        if toks[i].kind not in NAME_KINDS or (i > 0 and sql[toks[i - 1].start:toks[i - 1].end] == "."):
            i += 1
            continue
        j = i
        while j + 2 < n and sql[toks[j + 1].start:toks[j + 1].end] == "." and toks[j + 2].kind in NAME_KINDS:
            j += 2
        runs.append((toks[i], toks[j], ".".join(_part(sql, toks[k]) for k in range(i, j + 1, 2))))
        i = j + 1
    return runs


def _near_name(sql, toks, text, rule):
    """A (possibly qualified) name as a whole; `name: suffix` also takes a name the message has qualified further (MySQL
    adds the schema). Exact spelling first, then ignoring case; only one name may fit."""
    runs = _name_runs(sql, toks)
    for same in (lambda a, b: a == b, lambda a, b: a.upper() == b.upper()):
        found = [r for r in runs if same(r[2], text)]
        if not found and rule.get("name") == "suffix":
            found = [r for r in runs if len(text) > len(r[2]) and same(text[-len(r[2]) - 1:], "." + r[2])]
        if len(found) == 1:
            return found[0][0].start, found[0][1].end
        if found:
            return None
    return None


def _near_token(sql, toks, text, line, rule):
    if line is not None:
        toks = _on_line(sql, toks, line, rule)
    if rule.get("name"):
        return _near_name(sql, toks, text, rule)
    for same in (lambda t: sql[t.start:t.end] == text,
                 lambda t: t.value == text and t.kind == "identifier",
                 lambda t: sql[t.start:t.end].upper() == text.upper()):
        found = [t for t in toks if same(t)]
        if found:
            return _unique(found)
    return None


def _position(lexer, sql, toks, all_toks, position):
    """A 1-based character offset: the token at it (inside a string, such as a function body, the token of the body
    there), an unterminated comment there, the next token after white space, or the end."""
    i = position - 1
    for t in all_toks:
        if t.start <= i < t.end and t.kind == "comment" and t.unterminated:
            return t.start, t.end
    for t in toks:
        if t.end > i:
            if t.kind == "string" and t.start < i:
                inner = [k for k in lexer.tokens(sql[i:t.end]) if k.kind not in SKIP]
                if inner:
                    return i + inner[0].start, min(t.end, i + inner[0].end)
                return i, i
            return t.start, t.end
    return _end(toks)


def locate(specs: Specs, engine: str, version: str, sql: str, code, message: str,
           fields: dict | None = None, settings: dict[str, str] | None = None) -> dict | None:
    """{start, end, rule[, hint]} (string indices): the first rule that applies and gives a range; {rule} alone for a
    `none` rule (the message has no location); None when no rule gives a range. `hint`: the rule found the only token
    with the name the message gives, not a position the server sent (README, "Server errors")."""
    fields = fields or {}
    lexer = all_toks = toks = None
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
        if rule.get("line") == "group":
            if not (m and m.lastindex and m.lastindex >= 2 and m.group(2)):
                continue
            line = int(m.group(2))
        elif rule.get("line") == "field":
            if fields.get("line") is None:
                continue  # no line: the error is not in this text (SQL Server: it came from a module)
            line = int(fields["line"])
        if lexer is None:
            lexer = lexer_for(specs, engine, version, settings)
            all_toks = lexer.tokens(sql)
            toks = [t for t in all_toks if t.kind not in SKIP]
        rng = None
        if kind == "position":
            if fields.get("position") is None:
                continue
            rng = _position(lexer, sql, toks, all_toks, int(fields["position"]))
        elif kind == "end":
            rng = _end(toks)
        elif kind == "unterminated":
            found = [t for t in all_toks if t.unterminated]
            rng = (found[-1].start, found[-1].end) if found else None
        elif kind == "near-text":
            rng = _near_text(sql, toks, m.group(1), line, rule)
        elif kind == "near-token":
            rng = _near_token(sql, toks, m.group(1), line, rule)
        if rng is not None:
            return {"start": rng[0], "end": rng[1], "rule": rule["id"], **({"hint": True} if rule.get("hint") else {})}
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
