"""Statement classification (README, "Statement classification"): what kind of statement a unit is, from its first
words, and the facts a client needs about it (returns rows, writes, its effect on an open transaction, what it changes
in the session).

`classify` is the reference. It takes a unit as a client sends it (one unit after splitting), lexes it with the
session's settings, skips the prefix (SET STATEMENT ... FOR, a parenthesis, a WITH clause) to the main statement and
tries the rules of statements/<engine>.yaml in order: the first rule whose `match` fits the words at the start and whose
`contains` / `not_contains` words are present / absent at the statement's parenthesis level gives the class and the
facts. A statement ends at a terminator on its parenthesis level (outside blocks, for engines whose unit is a batch).

`classify_unit` classifies every statement of a unit: for engines whose unit is a batch of statements (`batch`, T-SQL),
the batch is split at terminators outside blocks; otherwise a unit is one statement.
"""
from __future__ import annotations

from .lexer import TRIVIA, lexer_for
from .specs import Specs, in_range

GAP = "*"  # in a match sequence: skip up to MAX_GAP tokens to the next element
NAME = "<name>"  # any name: an unquoted word or a quoted identifier
VARIABLE = "<variable>"  # a user / local variable (@x), not a system variable
MAX_GAP = 12
GAP_STOP = ("AS", "CREATE")  # a gap does not cross these words: they start an embedded statement or a body
FACTS = ("rows", "writes", "transaction", "changes")

_QUOTED = "\x00name"  # a quoted identifier in the word list
_VAR = "\x00variable"  # a user / local variable in the word list
TERMINATOR = ";"  # every terminator token (whatever its text, e.g. a DELIMITER) in the word list


def doc_for(specs: Specs, engine: str) -> dict | None:
    return next((d for d in specs.docs.get("statements", {}).values() if d["engine"] == engine), None)


def rules_for(specs: Specs, engine: str, version: str) -> list[dict]:
    return [r for r in (doc_for(specs, engine) or {}).get("rules", []) if in_range(version, r)]


def _words(sql: str, toks) -> list[str | None]:
    """Per significant token: its upper-case text if it is an unquoted word, a system variable's name (@@session.x:
    X), markers for a quoted identifier and a user variable, TERMINATOR for a terminator, the text of punctuation and
    operators; else None (literals never match a rule word)."""
    out = []
    for t in toks:
        if t.kind == "word":
            out.append(sql[t.start:t.end].upper())
        elif t.kind == "variable":
            out.append(sql[t.start:t.end].lstrip("@").split(".")[-1].upper() if t.sub == "system-variable" else _VAR)
        elif t.kind == "identifier":
            out.append(_QUOTED)
        elif t.kind == "terminator":
            out.append(TERMINATOR)
        elif t.kind in ("punctuation", "operator"):
            out.append(sql[t.start:t.end])
        else:
            out.append(None)
    return out


def _is_name(w) -> bool:
    """An unquoted word or a quoted identifier; the other entries of the word list are ASCII punctuation."""
    return w == _QUOTED or (bool(w) and w != _VAR and (w[0].isalnum() or w[0] in "_#$" or ord(w[0]) > 127))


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


def main_start(words: list, prefix: dict, i: int = 0) -> int:
    """The index of the main statement's first word, from the statement's first word i: MariaDB `SET STATEMENT ...
    FOR` skipped (`set_statement`), opening parentheses (a parenthesized query), and a WITH clause (`WITH [RECURSIVE]
    name [(columns)] AS [[NOT] MATERIALIZED] (...) [SEARCH ... | CYCLE ...] [, ...]`)."""
    if prefix.get("set_statement") and words[i:i + 2] == ["SET", "STATEMENT"]:
        depth = 0
        for j in range(i + 2, len(words)):
            if words[j] == "(":
                depth += 1
            elif words[j] == ")":
                depth -= 1
            elif words[j] == TERMINATOR:
                break
            elif depth == 0 and words[j] == "FOR":
                i = j + 1
                break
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
    if isinstance(element, list):
        return any(_element_fits(e, word) for e in element)
    if element == NAME:
        return _is_name(word)
    if element == VARIABLE:
        return word == _VAR
    return word == element


def match_at(words: list, i: int, seq: list, end: int | None = None) -> int | None:
    """The index after `seq` matched at i (before `end`), else None. Elements: a word, punctuation, a list of
    alternatives, NAME, VARIABLE or GAP. A gap takes the first fit of the next element within MAX_GAP tokens (no
    backtracking); it crosses an empty pair of parentheses, but no other opening parenthesis and no GAP_STOP word."""
    end = len(words) if end is None else end
    k = 0
    while k < len(seq):
        el = seq[k]
        if el == GAP:
            nxt, j, found = seq[k + 1], i, False
            while j < end and j - i <= MAX_GAP:
                if _element_fits(nxt, words[j]):
                    found = True
                    break
                if words[j] == "(":
                    if j + 1 < end and words[j + 1] == ")":
                        j += 2
                        continue
                    return None
                if words[j] in GAP_STOP:
                    return None
                j += 1
            if not found:
                return None
            i = j
            k += 1
            continue
        if i >= end or not _element_fits(el, words[i]):
            return None
        i += 1
        k += 1
    return i


def _level_words(words: list, i: int, end: int) -> set[str]:
    """The words of the statement on its own parenthesis level: depth 0, or the level a closing parenthesis of a
    skipped opening one (a parenthesized query: `(SELECT 1) UNION (SELECT 2) INTO @x`) leads to."""
    out, depth, floor = set(), 0, 0
    for w in words[i:end]:
        if w == "(":
            depth += 1
        elif w == ")":
            depth -= 1
            floor = min(floor, depth)
        elif depth == floor and w:
            out.add(w)
    return out


def _end(words: list, i: int, batch: dict | None) -> int:
    """The index of the terminator that ends the statement starting at i (len(words) if none): the first one outside
    parentheses, and for a batch also outside blocks (`batch.blocks`)."""
    blocks = (batch or {}).get("blocks", {})
    depth = block = 0
    for j in range(i, len(words)):
        w = words[j]
        nxt = words[j + 1] if j + 1 < len(words) else None
        if w == "(":
            depth += 1
        elif w == ")":
            depth -= 1
        elif w == TERMINATOR and depth <= 0 and block == 0:
            return j
        elif w in blocks.get("open", []) and nxt not in blocks.get("not_open_before", []):
            block += 1
        elif w in blocks.get("close", []) and nxt not in blocks.get("not_close_before", []) and block:
            block -= 1
    return len(words)


def _rule(words: list, i: int, end: int, rules: list[dict]) -> dict | None:
    present = _level_words(words, i, end)
    for rule in rules:
        if not any(match_at(words, i, seq, end) is not None for seq in rule["match"]):
            continue
        if rule.get("contains") and not present & set(rule["contains"]):
            continue
        if rule.get("not_contains") and present & set(rule["not_contains"]):
            continue
        return rule
    return None


def _prepare(specs: Specs, engine: str, version: str, sql: str, settings: dict[str, str] | None):
    doc = doc_for(specs, engine)
    if not doc:
        return None, [], []
    lexer = lexer_for(specs, engine, version, settings)
    toks = [t for t in lexer.tokens(sql) if t.kind not in TRIVIA]
    return doc, toks, _words(sql, toks)


def starts_statement(words: list, i: int, rules: list[dict]) -> bool:
    """The word at i starts a statement: a rule names it (not one for any name, such as a T-SQL call without EXEC)."""
    return any(seq[0] != NAME and _is_name(words[i]) and match_at(words, i, seq) is not None
               for r in rules for seq in r["match"])


def could_become(words: list, i: int, rules: list[dict], typing: bool = False) -> list[str]:
    """The classes of the rules the words from i to the end are only the start of (OPEN SYMMETRIC ... KEY). `typing`: the
    last word may go on (OPEN SYMM)."""
    def fits(el, k) -> bool:
        return _element_fits(el, words[k]) or typing and k == len(words) - 1 and _is_name(words[k]) and any(
            e.startswith(words[k]) for e in (el if isinstance(el, list) else [el]))

    def begins(seq) -> bool:
        k, gap = i, 0
        for el in seq:
            if k >= len(words):
                return True
            if el == GAP:
                gap = MAX_GAP
                continue
            while gap and k < len(words) and not fits(el, k) and words[k] not in ("(", *GAP_STOP):
                k, gap = k + 1, gap - 1
            if k >= len(words):
                return True
            if not fits(el, k):
                return False
            k, gap = k + 1, 0
        return k >= len(words)

    return [r["class"] for r in rules if any(begins(seq) for seq in r["match"])]


def _statements(doc: dict, words: list, rules: list[dict], first_only: bool = False, i: int = 0):
    """From word i on: (first index, main statement index, end index, rule) per statement. A unit that is no batch is one statement;
    its classification uses the words up to the first terminator outside parentheses."""
    batch = doc.get("batch")
    n = len(words)
    while i < n:
        while i < n and words[i] == TERMINATOR:
            i += 1
        if i >= n:
            return
        main = main_start(words, doc.get("prefix", {}), i)
        end = _end(words, main, batch) if main < n else n
        rule = _rule(words, main, end, rules) if main < end else None
        if batch:
            if rule and rule["id"] in batch.get("rest_of_batch", []):
                end = n
            while end < n:  # IF ... ; ELSE ...
                j = end
                while j < n and words[j] == TERMINATOR:
                    j += 1
                if j < n and words[j] in batch.get("continues", []):
                    end = _end(words, j + 1, batch)
                else:
                    break
        elif not first_only:
            end = n
            while end > i and words[end - 1] == TERMINATOR:
                end -= 1
        yield i, main, end, rule
        if first_only or not batch:
            return
        i = end


def _result(rule: dict | None, toks, main: int) -> dict | None:
    if not rule:
        return None
    out = {"class": rule["class"], "rule": rule["id"], "start": toks[main].start}
    out.update({k: rule[k] for k in FACTS if k in rule})
    return out


def classify(specs: Specs, engine: str, version: str, sql: str, settings: dict[str, str] | None = None) -> dict | None:
    """{class, rule, start (string index of the main statement), rows, writes, transaction[, changes]} for the first
    statement of `sql`, or None when no rule fits (an unknown statement) or it has no words."""
    doc, toks, words = _prepare(specs, engine, version, sql, settings)
    if not doc:
        return None
    for _i, main, _end_, rule in _statements(doc, words, rules_for(specs, engine, version), first_only=True):
        return _result(rule, toks, main)
    return None


def classify_unit(specs: Specs, engine: str, version: str, sql: str,
                  settings: dict[str, str] | None = None) -> list[dict]:
    """Every statement of a unit: [{start, end (string indices of the statement), statement (classify's answer or
    None)}]. One entry, unless the engine's unit is a batch (`batch`)."""
    doc, toks, words = _prepare(specs, engine, version, sql, settings)
    if not doc:
        return []
    return [{"start": toks[i].start, "end": toks[end - 1].end, "statement": _result(rule, toks, main)}
            for i, main, end, rule in _statements(doc, words, rules_for(specs, engine, version))]
