"""Completion at a cursor, level 1 (README, "Completion"): the slots that fit at an offset, the relation a qualifier
names, the relations in scope, the text a choice replaces and the call the cursor is in. Generic code over the tokens
of the unit around the cursor; the dialect adds the `completion` section of context/<dialect>.yaml. The client fills
the slots with names from its schema cache, the function catalogue and the data types. Approximations by design:
where the rules cannot decide, the answer is the slot `unknown`."""

from __future__ import annotations

from dataclasses import dataclass, field

from .specs import Specs

SLOTS = ["keyword", "function", "type", "schema", "table", "column", "relation", "new-name", "new-alias", "unknown"]
EXPRESSION = ["column", "function", "keyword"]
CURSOR = "|"


@dataclass
class Tok:
    text: str
    up: str | None  # upper-case text of a word, else None
    kind: str
    start: int
    end: int
    cls: str = ""


@dataclass
class Level:
    """One query level: the tokens between a statement start or '(' and its closing ')'."""
    start: int  # index into toks
    end: int
    parent: "Level | None" = None
    children: list = field(default_factory=list)


def _tokens(specs: Specs, engine: str, version: str, sql: str) -> list[Tok]:
    from .highlight import classify
    from .lexer import lexer_for

    lexer = lexer_for(specs, engine, version)
    out = []
    for c in classify(lexer, engine, version, sql, specs):
        if c.cls.startswith("comment."):
            continue
        t = c.token
        out.append(Tok(sql[t.start:t.end], sql[t.start:t.end].upper() if t.kind == "word" else None, t.kind,
                       t.start, t.end, c.cls))
    return out


def _unit(specs: Specs, engine: str, version: str, sql: str, offset: int) -> tuple[str, int]:
    """The statement (or batch) around the offset, and the offset in it."""
    from .lexer import lexer_for, split

    lexer = lexer_for(specs, engine, version)
    units = [u for u in split(lexer, sql) if u.start <= offset]
    if not units:
        return "", 0
    u = units[-1]
    gap = sql[u.end:offset]
    terminator = lexer.default_terminator
    if offset > u.end and (terminator and terminator in gap):
        return "", 0  # after the terminator: a new statement
    return sql[u.start:max(u.end, offset)], offset - u.start


class _Rules:
    def __init__(self, rules: dict):
        c = rules.get("completion", {})
        self.clauses = [(seq, cl) for cl in c.get("clauses", []) for seq in cl["open"]]
        self.clauses.sort(key=lambda x: -len(x[0]))
        self.alias = (c.get("alias") or "AS").upper()
        self.not_alias = {w.upper() for w in c.get("not_alias", [])}
        self.qualifier = rules.get("highlight", {}).get("qualifier", ".")
        self.cte = c.get("cte")


def _match(toks, i, seq) -> int | None:
    for w in seq:
        if i >= len(toks) or toks[i].up != w.upper():
            return None
        i += 1
    return i


def _depths(toks) -> list[int]:
    d, out = 0, []
    for t in toks:
        if t.kind == "punctuation" and t.text == ")":
            d -= 1
        out.append(d)
        if t.kind == "punctuation" and t.text == "(":
            d += 1
    return out


def _name_at(toks, i, dot) -> tuple[list[str], int] | None:
    """A (qualified) name at i: its parts and the index after it."""
    if i >= len(toks) or toks[i].kind not in ("word", "identifier") or toks[i].cls.startswith("keyword.reserved"):
        return None
    parts, j = [_unquote(toks[i])], i + 1
    while j + 1 < len(toks) and toks[j].text == dot and toks[j + 1].kind in ("word", "identifier"):
        parts.append(_unquote(toks[j + 1]))
        j += 2
    return parts, j


def _unquote(t: Tok) -> str:
    if t.kind == "identifier" and len(t.text) >= 2:
        return t.text[1:-1]
    return t.text


def _close(toks, depths, i) -> int:
    """Index of the ')' that closes the '(' at i (or len(toks))."""
    for j in range(i + 1, len(toks)):
        if toks[j].text == ")" and toks[j].kind == "punctuation" and depths[j] == depths[i]:
            return j
    return len(toks)


def _select_columns(toks, depths, start, end, rules) -> list[str]:
    """Plain names and aliases of a select list (between SELECT and FROM at the level of `start`)."""
    level = depths[start]
    i = start
    while i < end and toks[i].up != "SELECT":
        i += 1
    i += 1
    cols, item = [], []
    while i < end:
        t = toks[i]
        if depths[i] == level and (t.up in ("FROM", "WHERE", "GROUP", "ORDER", "LIMIT", "UNION", "HAVING", "INTO")
                                   or (t.text == "," and t.kind == "punctuation")):
            cols.append(_item_name(item, rules))
            item = []
            if t.text != ",":
                break
        else:
            item.append(t)
        i += 1
    else:
        cols.append(_item_name(item, rules))
    return [c for c in cols if c]


def _item_name(item, rules) -> str | None:
    if not item:
        return None
    last = item[-1]
    if len(item) >= 2 and item[-2].up == rules.alias and last.kind in ("word", "identifier"):
        return _unquote(last)
    if last.kind in ("word", "identifier") and (len(item) == 1 or item[-2].text == rules.qualifier
                                                 or item[-2].kind in ("word", "identifier", "punctuation")):
        if len(item) == 1 or item[-2].text == rules.qualifier or item[-2].text == ")" or item[-2].kind == "identifier" \
                or (item[-2].kind == "word" and item[-2].cls in ("identifier", "keyword.nonreserved")):
            return _unquote(last)
    return None


def _relations(toks, depths, lo, hi, rules, ctes) -> list[dict]:
    """Relation references of one query level (tokens lo..hi at depths[lo])."""
    level = depths[lo] if lo < len(toks) else 0
    out = []
    i = lo
    while i < hi:
        t = toks[i]
        if depths[i] != level:
            i += 1
            continue
        clause = None
        for seq, cl in rules.clauses:  # the longest opener here (CREATE TABLE before TABLE)
            j = _match(toks, i, seq)
            if j is not None:
                clause = (j, cl)
                break
        if not clause:
            i += 1
            continue
        j, cl = clause
        if cl["slot"] != "relation":
            i = j
            continue
        while j < hi:
            if toks[j].text == "(" and toks[j].kind == "punctuation":  # derived table
                k = _close(toks, depths, j)
                cols = _select_columns(toks, depths, j + 1, k, rules) if j + 1 < len(toks) and toks[j + 1].up == "SELECT" else []
                a = j = k + 1
                if a < hi and toks[a].up == rules.alias:
                    a += 1
                if a < hi and toks[a].kind in ("word", "identifier") and (toks[a].up or "") not in rules.not_alias:
                    out.append({"name": None, "alias": _unquote(toks[a]), "kind": "derived", "columns": cols})
                    j = a + 1
            else:
                named = _name_at(toks, j, rules.qualifier)
                if not named:
                    break
                parts, j = named
                ref = {"name": ".".join(parts), "kind": "table"}
                if len(parts) == 1 and parts[0].lower() in ctes:
                    ref.update(kind="cte", columns=ctes[parts[0].lower()])
                a = j
                if a < hi and toks[a].up == rules.alias:
                    a += 1
                if a < hi and toks[a].kind in ("word", "identifier") and (toks[a].up or "") not in rules.not_alias \
                        and not toks[a].cls.startswith("keyword.reserved"):
                    ref["alias"] = _unquote(toks[a])
                    j = a + 1
                out.append(ref)
            if not cl.get("list") or j >= hi or toks[j].text != ",":
                break
            j += 1
        i = j
    return out


def _ctes(toks, depths, rules) -> dict[str, list[str]]:
    """CTE name -> columns, from WITH [RECURSIVE] name [(cols)] AS (select) at any level."""
    out = {}
    for i, t in enumerate(toks):
        if t.up != "WITH":
            continue
        j = i + 1
        if j < len(toks) and toks[j].up == "RECURSIVE":
            j += 1
        while j < len(toks) and toks[j].kind in ("word", "identifier"):
            name = _unquote(toks[j]).lower()
            j += 1
            cols = None
            if j < len(toks) and toks[j].text == "(":
                k = _close(toks, depths, j)
                cols = [_unquote(x) for x in toks[j + 1:k] if x.kind in ("word", "identifier")]
                j = k + 1
            if j >= len(toks) or toks[j].up != rules.alias:
                break
            j += 1
            if j < len(toks) and toks[j].text == "(":
                k = _close(toks, depths, j)
                out[name] = cols if cols is not None else _select_columns(toks, depths, j + 1, k, rules)
                j = k + 1
            if j < len(toks) and toks[j].text == ",":
                j += 1
                continue
            break
    return out


def _signature(specs, engine, version, toks, depths, cursor_index) -> dict | None:
    """The innermost call around the cursor (argument index from 0) and the enclosing calls."""
    from .functions import resolve_list

    calls = []
    stack = []
    for i in range(cursor_index):
        t = toks[i]
        if t.kind == "punctuation" and t.text == "(":
            is_call = i > 0 and toks[i - 1].kind == "word" and toks[i - 1].end == t.start
            stack.append([toks[i - 1].text if is_call else None, 0])
        elif t.kind == "punctuation" and t.text == ")" and stack:
            stack.pop()
        elif t.kind == "punctuation" and t.text == "," and stack:
            stack[-1][1] += 1
    calls = [{"function": name, "argument": arg} for name, arg in reversed(stack) if name]
    if not calls or stack[-1][0] is None:
        return None
    doc = resolve_list(specs, engine, version)
    funcs = {f["name"].upper(): f for f in (doc or {}).get("functions", [])}
    inner = dict(calls[0])
    f = funcs.get(inner["function"].upper())
    if f:
        inner["signatures"] = f["signatures"]
    inner["outer"] = calls[1:]
    return inner


def _placeholder_type(specs: Specs, engine: str, version: str) -> str | None:
    """A one-word type spelling valid as a column type and in CAST (where the engine has CAST)."""
    from .types import resolve_list

    doc = resolve_list(specs, engine, version) if engine in specs.docs["types"] else None
    words = [t["name"] for t in (doc or {}).get("types", []) if " " not in t["name"] and t["column"]
             and t.get("cast", True)]
    for w in ("INTEGER", "integer", "INT", "int", "TEXT", "text"):
        if w in words:
            return w
    return words[0] if words else None


def complete(specs: Specs, engine: str, version: str, sql: str, offset: int) -> dict:
    from .context import rules_for

    rules = _Rules(rules_for(specs, engine) or {})
    text, pos = _unit(specs, engine, version, sql, offset)
    base = offset - pos
    toks = _tokens(specs, engine, version, text)
    # the token the cursor is in or at the end of: that text is replaced
    current = next((k for k, t in enumerate(toks) if t.start < pos <= t.end and t.kind in ("word", "identifier")), None)
    replace = {"start": base + (toks[current].start if current is not None else pos),
               "end": base + (toks[current].end if current is not None else pos)}
    replace["text"] = sql[replace["start"]:replace["end"]]
    ci = current if current is not None else next((k for k, t in enumerate(toks) if t.start >= pos), len(toks))
    depths = _depths(toks)
    before = toks[:ci]
    answer = {"slots": ["unknown"], "qualifier": None, "relations": [], "replace": replace,
              "signature": _signature(specs, engine, version, toks, depths, ci)}

    # the query level of the cursor: back to the '(' that opens it, forward to its ')'
    level = (depths[ci - 1] + (1 if toks[ci - 1].kind == "punctuation" and toks[ci - 1].text == "(" else 0)) if ci else 0
    lo = 0
    for k in range(ci - 1, -1, -1):
        if toks[k].text == "(" and toks[k].kind == "punctuation" and depths[k] == level - 1:
            lo = k + 1
            break
    hi = len(toks)
    for k in range(ci, len(toks)):
        if toks[k].text == ")" and toks[k].kind == "punctuation" and depths[k] == level - 1:
            hi = k
            break
    ctes = _ctes(toks, depths, rules)
    # relations in scope: this level and the enclosing ones
    rels, l, h = [], lo, hi
    while True:
        rels += [r for r in _relations(toks, depths, l, h, rules, ctes) if r not in rels]
        if l == 0:
            break
        opener = l - 1
        outer = depths[opener]
        l = next((k + 1 for k in range(opener - 1, -1, -1) if toks[k].text == "(" and depths[k] == outer - 1), 0)
        h = next((k for k in range(opener, len(toks)) if toks[k].text == ")" and depths[k] == outer - 1), len(toks))
    answer["relations"] = rels

    prev = [k for k in range(lo, ci) if depths[k] == level]
    # qualifier: name '.' before the cursor
    if len(prev) >= 2 and toks[prev[-1]].text == rules.qualifier and toks[prev[-2]].kind in ("word", "identifier"):
        q = _unquote(toks[prev[-2]])
        rel = next((r for r in rels if (r.get("alias") or "").lower() == q.lower()
                    or (not r.get("alias") and (r.get("name") or "").split(".")[-1].lower() == q.lower())), None)
        answer["qualifier"] = {"text": q, "relation": rel}
        answer["slots"] = ["column"] if rel else ["table", "column", "function"]
        return answer

    if not before or (before and before[-1].kind in ("terminator",)):
        answer["slots"] = ["keyword"]
        return answer
    # a type position of the context rules: classify the statement with a placeholder word at the cursor
    # (a type spelling as placeholder: the rules mark it type exactly at a type position)
    word = _placeholder_type(specs, engine, version)
    marker = None
    if word:
        cut = toks[current].start if current is not None else pos
        probe = text[:cut] + f" {word} " + text[(toks[current].end if current is not None else pos):]
        marker = next((t for t in _tokens(specs, engine, version, probe) if t.start == cut + 1), None)

    # the last clause opener at this level before the cursor
    clause, after, best = None, None, None
    for k in prev:  # the opener that ends last; of those ending at the same token the longest (CREATE TABLE, not TABLE)
        for seq, cl in rules.clauses:
            j = _match(toks, k, seq)
            if j is not None and j <= ci and all(depths[m] == level for m in range(k, j)):
                if best is None or j > best[0] or (j == best[0] and k < best[1]):
                    best, clause, after = (j, k), cl, j
    if marker is not None and marker.cls == "type":
        answer["slots"] = ["type"]
        return answer
    # inside a call's parentheses: an argument
    if answer["signature"] and level > 0 and lo > 0 and toks[lo - 1].text == "(" and lo >= 2 \
            and toks[lo - 2].kind == "word" and toks[lo - 2].end == toks[lo - 1].start and toks[lo - 2].cls == "function":
        answer["slots"] = EXPRESSION
        return answer
    if clause is None:
        return answer
    items = [k for k in prev if k >= after]
    last = toks[items[-1]] if items else None
    slot = clause["slot"]
    if slot == "relation":
        if last is not None and any((toks[k].up or "") in rules.not_alias for k in items):
            pass  # the table references ended with a clause the rules do not describe (LIMIT): unknown
        elif last is None or last.text == ",":
            answer["slots"] = ["relation"]
        elif last.up == rules.alias:
            answer["slots"] = ["new-alias"]
        elif len(items) == 1 or toks[items[-2]].text in (",", rules.qualifier) or last.text == ")":
            answer["slots"] = ["new-alias", "keyword"]
        else:
            answer["slots"] = ["keyword"]
    elif slot == "expression":
        if last is None or last.text in (",", "(") or last.kind == "operator" or (last.cls.startswith("keyword")
                                                                                     and last.up != rules.alias):
            answer["slots"] = EXPRESSION
        elif last.up == rules.alias:
            answer["slots"] = ["new-alias"]
        else:
            answer["slots"] = ["keyword"]
    elif slot == "column":
        answer["slots"] = ["column"] if last is None or last.text in (",", "(") else ["keyword"]
    elif slot == "new-name":
        answer["slots"] = ["new-name"] if last is None else ["unknown"]
    return answer


def complete_marked(specs: Specs, engine: str, version: str, sql_with_cursor: str) -> dict:
    """complete() for a statement with the cursor written as '|' (the first one)."""
    offset = sql_with_cursor.index(CURSOR)
    return complete(specs, engine, version, sql_with_cursor[:offset] + sql_with_cursor[offset + 1:], offset)


# --- the corpus (tests/completion) --------------------------------------------------------------------------------

def render(answer: dict) -> dict:
    """The answer in the corpus' compact form (schemas/completion.schema.json)."""
    def rel(r):
        text = (r.get("name") or "(derived)") + (f" AS {r['alias']}" if r.get("alias") else "")
        if r["kind"] == "cte":
            text += " [cte]"
        if r.get("columns"):
            text += f" ({', '.join(r['columns'])})"
        return text
    q = answer["qualifier"]
    sig = answer["signature"]
    return {
        "slots": answer["slots"],
        "qualifier": q["text"] if q else None,
        "qualifier_relation": ((q["relation"].get("name") or q["relation"].get("alias")) if q and q["relation"] else None),
        "relations": [rel(r) for r in answer["relations"]],
        "replace": answer["replace"]["text"],
        "signature": (f"{sig['function']}#{sig['argument']}"
                      + (" in " + ", ".join(f"{o['function']}#{o['argument']}" for o in sig["outer"]) if sig["outer"] else "")
                      if sig else None),
    }


def case_applies(case: dict, engine: str, version: str) -> bool:
    from .specs import in_range

    rng = case.get("engines")
    return rng is None or (engine in rng and in_range(version, rng[engine]))


def check_case(specs: Specs, case: dict, engine: str, version: str) -> list[str]:
    got = render(complete_marked(specs, engine, version, case["sql"]))
    return [f"{case['sql']!r} on {engine} {version}: {k} is {got[k]!r}, expected {v!r}"
            for k, v in case["expect"].items() if got[k] != v]


def completed_sql(specs: Specs, engine: str, version: str, case: dict) -> str:
    """The statement with `complete` in place of the replace range."""
    offset = case["sql"].index(CURSOR)
    sql = case["sql"][:offset] + case["sql"][offset + 1:]
    a = complete(specs, engine, version, sql, offset)
    return sql[:a["replace"]["start"]] + case["complete"] + sql[a["replace"]["end"]:]
