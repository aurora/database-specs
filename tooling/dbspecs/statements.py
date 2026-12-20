"""Statement classification (README, "Statement classification"): what kind of statement a unit is, from its first
words, and the facts a client needs about it (returns rows, writes, its effect on an open transaction, what it changes
in the session).

`classify` is the reference. It takes one statement as a client sends it (one unit after splitting), lexes it with the
session's settings, skips the prefix (a parenthesis, a WITH clause) to the main statement and tries the rules of
statements/<engine>.yaml in order: the first rule whose `match` fits the words at the start and whose `contains` /
`not_contains` words are present / absent at parenthesis depth 0 gives the class and the facts.
"""
from __future__ import annotations

from .lexer import TRIVIA, lexer_for
from .specs import Specs, in_range

GAP = "*"  # in a match sequence: skip up to MAX_GAP tokens (not a parenthesis) to the next element
MAX_GAP = 12
FACTS = ("rows", "writes", "transaction", "changes")


def doc_for(specs: Specs, engine: str) -> dict | None:
    return next((d for d in specs.docs.get("statements", {}).values() if d["engine"] == engine), None)


def rules_for(specs: Specs, engine: str, version: str) -> list[dict]:
    return [r for r in (doc_for(specs, engine) or {}).get("rules", []) if in_range(version, r)]


def _words(sql: str, toks) -> list[str | None]:
    """Per significant token: its upper-case text if it is an unquoted word, a system variable's name (@@session.x:
    X), else None (quoted names, literals, user variables never match a rule word); punctuation keeps its text."""
    out = []
    for t in toks:
        if t.kind == "word":
            out.append(sql[t.start:t.end].upper())
        elif t.kind == "variable" and t.sub == "system-variable":
            out.append(sql[t.start:t.end].lstrip("@").split(".")[-1].upper())
        elif t.kind in ("punctuation", "operator", "terminator"):
            out.append(sql[t.start:t.end])
        else:
            out.append(None)
    return out


def _close(words: list, i: int) -> int:
    """Index after the parenthesis group that opens at i."""
    depth = 0
    for j in range(i, len(words)):
        if words[j] == "(":
            depth += 1
        elif words[j] == ")":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(words)


def main_start(words: list, prefix: dict) -> int:
    """The index of the main statement's first word: opening parentheses skipped (a parenthesized query), and a WITH
    clause (`WITH [RECURSIVE] name [(columns)] AS [[NOT] MATERIALIZED] (...) [SEARCH ... | CYCLE ...] [, ...]`)."""
    i = 0
    while prefix.get("parenthesis") and i < len(words) and words[i] == "(":
        i += 1
    if prefix.get("with") and i < len(words) and words[i] == "WITH":
        i += 1
        if i < len(words) and words[i] == "RECURSIVE":
            i += 1
        while i < len(words):
            i += 1  # the name
            if i < len(words) and words[i] == "(":
                i = _close(words, i)
            if i < len(words) and words[i] == "AS":
                i += 1
            while i < len(words) and words[i] in ("NOT", "MATERIALIZED"):
                i += 1
            if i < len(words) and words[i] == "(":
                i = _close(words, i)
            while i < len(words) and words[i] in ("SEARCH", "CYCLE"):  # PostgreSQL: up to the next CTE or statement
                while i < len(words) and words[i] != "," and words[i] not in prefix.get("after_with", []):
                    i = _close(words, i) if words[i] == "(" else i + 1
            if i < len(words) and words[i] == ",":
                i += 1
                continue
            break
        while prefix.get("parenthesis") and i < len(words) and words[i] == "(":
            i += 1
    return i


def _element_fits(element, word) -> bool:
    if word is None:
        return False
    return word in element if isinstance(element, list) else word == element


def match_at(words: list, i: int, seq: list) -> int | None:
    """The index after `seq` matched at i, else None. Elements: a word, a list of alternative words, or GAP."""
    k = 0
    while k < len(seq):
        el = seq[k]
        if el == GAP:
            nxt = seq[k + 1]
            for j in range(i, min(len(words), i + MAX_GAP + 1)):
                if _element_fits(nxt, words[j]):
                    i = j
                    break
                if words[j] == "(":
                    return None
            else:
                return None
            k += 1
            continue
        if i >= len(words) or not _element_fits(el, words[i]):
            return None
        i += 1
        k += 1
    return i


def _depth0(words: list, i: int) -> set[str]:
    out, depth = set(), 0
    for w in words[i:]:
        if w == "(":
            depth += 1
        elif w == ")":
            depth -= 1
        elif depth == 0 and w:
            out.add(w)
    return out


def classify(specs: Specs, engine: str, version: str, sql: str, settings: dict[str, str] | None = None) -> dict | None:
    """{class, rule, start (string index of the main statement), rows, writes, transaction[, changes]} for one
    statement, or None when no rule fits (an unknown statement) or it has no words."""
    doc = doc_for(specs, engine)
    if not doc:
        return None
    lexer = lexer_for(specs, engine, version, settings)
    toks = [t for t in lexer.tokens(sql) if t.kind not in TRIVIA]
    while toks and toks[-1].kind == "terminator":
        toks.pop()
    while toks and toks[0].kind == "terminator":  # T-SQL habit: ;WITH ...
        toks.pop(0)
    if not toks:
        return None
    words = _words(sql, toks)
    start = main_start(words, doc.get("prefix", {}))
    if start >= len(words):
        return None
    present = _depth0(words, start)
    for rule in rules_for(specs, engine, version):
        if not any(match_at(words, start, seq) is not None for seq in rule["match"]):
            continue
        if rule.get("contains") and not present & set(rule["contains"]):
            continue
        if rule.get("not_contains") and present & set(rule["not_contains"]):
            continue
        out = {"class": rule["class"], "rule": rule["id"], "start": toks[start].start}
        out.update({k: rule[k] for k in FACTS if k in rule})
        return out
    return None
