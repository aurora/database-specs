"""Completion at a cursor, level 1 (README, "Completion"): the slots that fit at an offset, the relation a qualifier
names, the relations and CTEs in scope, the text a choice replaces and the call the cursor is in. Generic code over the
tokens of the unit around the cursor; the dialect adds the `completion` section of context/<dialect>.yaml. The client
fills the slots with names from its schema cache, the function catalogue and the data types. Approximations by design:
where the rules cannot decide, the answer is the slot `unknown` (unknown is better than wrong); inside a string, a
comment or a variable there is nothing to complete (no slots)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .specs import Specs

SLOTS = ["keyword", "function", "type", "schema", "table", "column", "relation", "procedure", "argument", "time-zone",
         "use-hint", "new-name", "new-alias", "unknown"]
EXPRESSION = ["column", "function", "keyword"]
CURSOR = "|"
# words glued to '(' that are no calls
NOT_CALLS = {"EXISTS", "IN", "ANY", "SOME", "ALL", "OVER", "FILTER", "WITHIN", "VALUES", "USING", "AS", "ON", "KEY",
             "INDEX", "UNIQUE", "CHECK", "PRIMARY", "REFERENCES", "LATERAL", "ROW", "ARRAY", "TABLE", "INTO", "WITH"}
# words that separate the arguments of a call with its own syntax: the position is not a positional argument
KEYWORD_SEPARATORS = {"FROM", "FOR", "IN", "USING", "AS", "PLACING"}
STRING_START = re.compile(r"(?:N|E|U&)?'", re.I)  # a literal that can hold a name (not B'', X'', $$)
SUBQUERY_STARTS = {"SELECT", "WITH", "VALUES"}


@dataclass
class Tok:
    text: str
    up: str | None  # upper-case text of a word, else None
    kind: str
    start: int
    end: int
    cls: str = ""
    value: str | None = None  # quoted names: the name between the quotes
    called: list[str] | None = None  # the '(' of CALL name (...): the parts of the name

    def punct(self, text: str) -> bool:
        return self.kind in ("punctuation", "operator") and self.text == text


def _classified(specs: Specs, engine: str, version: str, sql: str):
    from .highlight import classify
    from .lexer import lexer_for

    return classify(lexer_for(specs, engine, version), engine, version, sql, specs)


def _tokens(specs: Specs, engine: str, version: str, sql: str) -> list[Tok]:
    out = []
    for c in _classified(specs, engine, version, sql):
        if c.cls.startswith("comment."):
            continue
        t = c.token
        out.append(Tok(sql[t.start:t.end], sql[t.start:t.end].upper() if t.kind == "word" else None, t.kind,
                       t.start, t.end, c.cls, t.value if t.kind == "identifier" else None))
    return out


def _unit(specs: Specs, engine: str, version: str, sql: str, offset: int) -> tuple[str, int]:
    """The statement (or batch) around the offset, and the offset of its start in the input."""
    from .lexer import lexer_for, split

    lexer = lexer_for(specs, engine, version)
    units = [u for u in split(lexer, sql) if u.start <= offset]
    if not units:
        return "", offset
    u = units[-1]
    if offset > u.end:  # after the unit: a terminator (also one a DELIMITER set) in between starts a new statement
        for t in lexer.tokens(sql):
            if u.end <= t.start < offset and t.kind in ("terminator", "batch-separator", "delimiter-command"):
                return "", offset
    return sql[u.start:max(u.end, offset)], u.start


class _Rules:
    def __init__(self, rules: dict):
        c = rules.get("completion", {})
        hl = rules.get("highlight", {})
        self.clauses = [(seq, cl) for cl in c.get("clauses", []) for seq in cl["open"]]
        self.clauses.sort(key=lambda x: -len(x[0]))
        self.alias = (c.get("alias") or "AS").upper()
        self.not_alias = {w.upper() for w in c.get("not_alias", [])}
        self.stop = {w.upper() for w in c.get("stop", [])}
        self.set_operators = {w.upper() for w in c.get("set_operators", ["UNION", "EXCEPT", "INTERSECT"])}
        self.skip = [list(s) for s in c.get("skip", [])] + [list(s) for s in hl.get("name_skip", [])]
        self.qualifier = hl.get("qualifier", ".")
        self.strings = c.get("strings", [])
        self.lateral = (c.get("lateral") or "LATERAL").upper()


def _match(toks, i, seq, dot=".") -> int | None:
    """End index if the sequence matches at i: words (ignoring case), literal tokens, $name, $number."""
    for w in seq:
        if i >= len(toks):
            return None
        if w == "$name":
            if toks[i].kind not in ("word", "identifier"):
                return None
            i += 1
            while i + 1 < len(toks) and toks[i].text == dot and toks[i + 1].kind in ("word", "identifier"):
                i += 2
            continue
        if w == "$number":
            if toks[i].kind == "number":
                i += 1
                continue
            if toks[i].punct("(") and i + 2 < len(toks) and toks[i + 1].kind == "number" and toks[i + 2].punct(")"):
                i += 3
                continue
            return None
        if toks[i].kind == "word":
            if toks[i].up != w.upper():
                return None
        elif toks[i].text != w:
            return None
        i += 1
    return i


def _skip(toks, i, seqs, dot=".") -> int:
    changed = True
    while changed:
        changed = False
        for s in seqs:
            j = _match(toks, i, s, dot)
            if j is not None and j > i:
                i, changed = j, True
                break
    return i


def _depths(toks) -> list[int]:
    d, out = 0, []
    for t in toks:
        if t.punct(")"):
            d -= 1
        out.append(d)
        if t.punct("("):
            d += 1
    return out


def _unquote(t: Tok) -> str:
    return t.text if t.value is None else t.value


def _close(toks, depths, i) -> int:
    """Index of the ')' that closes the '(' at i (or len(toks))."""
    for j in range(i + 1, len(toks)):
        if toks[j].punct(")") and depths[j] == depths[i]:
            return j
    return len(toks)


def _opener_of(toks, lo) -> int | None:
    """Index of the '(' that opens the level starting at lo."""
    return lo - 1 if lo > 0 and toks[lo - 1].punct("(") else None


def _is_call(toks, k) -> bool:
    """The '(' at k belongs to a call: a word glued to it that is no keyword construct and starts no subquery."""
    if toks[k].called:
        return True
    if k == 0 or toks[k - 1].kind != "word" or toks[k - 1].end != toks[k].start:
        return False
    if (toks[k - 1].up or "") in NOT_CALLS:
        return False
    if k + 1 < len(toks) and (toks[k + 1].up or "") in SUBQUERY_STARTS:
        return False
    if k >= 2 and (toks[k - 2].up or "") in ("FUNCTION", "PROCEDURE"):
        return False  # a parameter list
    if toks[k - 1].cls == "type":
        return False  # a type's length or precision: CAST(a AS CHAR(10))
    j = k - 1
    while j >= 2 and toks[j - 1].text == ".":
        j -= 2
    if j >= 1 and (toks[j - 1].up or "") in ("INTO", "REFERENCES", "TABLE"):
        return False  # a column list after a table name: INSERT INTO t(a), REFERENCES t(id)
    return True


def _select_columns(toks, depths, start, end, rules) -> list[str] | None:
    """Names of a select list's items (between SELECT and FROM at the level of `start`), or None when one item has no
    name of its own (an expression without alias, a *): the list would look complete although it is not."""
    level = depths[start] if start < len(toks) else 0
    i = start
    while i < end and toks[i].up != "SELECT":
        i += 1
    i = _skip(toks, i + 1, [["DISTINCT"], ["ALL"], ["TOP", "$number"], ["SQL_CALC_FOUND_ROWS"], ["DISTINCTROW"]],
              rules.qualifier)
    stops = {"FROM", "WHERE", "GROUP", "ORDER", "LIMIT", "HAVING", "INTO", "WINDOW", "FOR", "OFFSET", "FETCH",
             "OPTION"} | rules.set_operators
    cols, item = [], []
    while i <= end:
        t = toks[i] if i < end else None
        if t is None or (depths[i] == level and ((t.up or "") in stops or t.punct(","))):
            cols.append(_item_name(item, rules))
            item = []
            if t is None or not t.punct(","):
                break
        else:
            item.append(t)
        i += 1
    return None if not cols or any(c is None for c in cols) else cols


def _item_name(item, rules) -> str | None:
    if not item or any(t.punct("*") for t in item):
        return None
    last = item[-1]
    if last.kind not in ("word", "identifier") or last.cls.startswith("keyword.reserved"):
        return None
    if len(item) >= 2 and item[-2].up == rules.alias:
        return _unquote(last)
    if len(item) == 1 or item[-2].text == rules.qualifier:
        return _unquote(last)  # a plain or qualified column
    if item[-2].punct(")") or item[-2].kind in ("identifier", "number", "string") \
            or (item[-2].kind == "word" and item[-2].cls in ("identifier", "keyword.nonreserved")):
        return _unquote(last)  # an alias without AS
    return None


def _column_list(toks, depths, j, end) -> list[str] | None:
    """Names of a parenthesised column list at j (AS x (a, b), WITH c (x, y))."""
    if j < end and toks[j].punct("("):
        k = _close(toks, depths, j)
        return [_unquote(x) for x in toks[j + 1:k] if x.kind in ("word", "identifier")]
    return None


def _branch(toks, depths, lo, hi, at, rules) -> tuple[int, int]:
    """The part of a level between set operators (UNION, EXCEPT, ...) that holds index `at`."""
    level = depths[lo] if lo < len(toks) else 0
    b_lo, b_hi = lo, hi
    for k in range(lo, hi):
        if depths[k] == level and (toks[k].up or "") in rules.set_operators:
            if k < at:
                b_lo = k + 1
            elif b_hi == hi:
                b_hi = k
    return b_lo, b_hi


def _opener_ok(toks, i, cl, rules) -> bool:
    """unless_after, only_after and the statement condition `in` (the statement, or what follows its WITH, starts so)."""
    before = (toks[i - 1].up or toks[i - 1].text) if i > 0 else None
    if before is not None and cl.get("only_after") and before not in {w.upper() for w in cl["only_after"]}:
        return False
    if before in {w.upper() for w in cl.get("unless_after", [])}:
        return False
    if cl.get("in"):
        stmt_start = _skip(toks, 0, [["WITH", "RECURSIVE"]], rules.qualifier)
        return any(_match(toks, 0, s, rules.qualifier) is not None
                   or _match(toks, stmt_start, s, rules.qualifier) is not None for s in cl["in"])
    return True


def _choose_clause(toks, depths, lo, at, level, rules):
    """The clause opener at this level before `at` that ends last (the longest of those ending at the same token);
    (clause, index after the opener). Inside a procedure clause nothing opens (OUTPUT after an argument of EXEC); when
    it ended before `at` and nothing opened since, there is no clause."""
    best, inside = None, lo
    for k in range(lo, at):
        if depths[k] != level or k < inside:
            continue
        for seq, cl in rules.clauses:
            j = _match(toks, k, seq, rules.qualifier)
            if j is None or j > at or not all(depths[m] == level for m in range(k, j)) or not _opener_ok(toks, k, cl, rules):
                continue
            end = _procedure_clause(toks, depths, cl, j, at, rules)["end"] if cl["slot"] == "procedure" else at
            if best is None or j > best[1] or (j == best[1] and k < best[2]):
                best = (cl, j, k, seq, end)
            if cl["slot"] == "procedure":
                inside = max(inside, end)
    return (best[0], best[1], best[3]) if best and best[4] == at else None


def _choose_clause_at(toks, i, hi, rules):
    """The opener that starts at i (the longest)."""
    for seq, cl in rules.clauses:
        j = _match(toks, i, seq, rules.qualifier)
        if j is not None and j <= hi and _opener_ok(toks, i, cl, rules):
            return cl, j
    return None


def _relations(toks, depths, lo, hi, rules, ctes, typing) -> list[dict]:
    """Relation references of one query level (tokens lo..hi at depths[lo]); a reference that contains the word being
    typed (index `typing`, -1 for none) is left out, and that word is no alias."""
    level = depths[lo] if lo < len(toks) else 0
    out = []
    i = lo
    while i < hi:
        if depths[i] != level:
            i += 1
            continue
        found = _choose_clause_at(toks, i, hi, rules)
        if not found:
            i += 1
            continue
        cl, j = found
        if cl["slot"] != "relation":
            i = j
            continue
        while j < hi:
            j = _skip(toks, j, rules.skip, rules.qualifier)
            if j >= hi:
                break
            if toks[j].punct("("):  # derived table (a parenthesised join is not followed)
                k = _close(toks, depths, j)
                cols = _select_columns(toks, depths, j + 1, k, rules) if j + 1 < len(toks) and \
                    (toks[j + 1].up or "") in SUBQUERY_STARTS else None
                ref = {"name": None, "kind": "derived", "span": (j, k)}
                if cols is not None:
                    ref["columns"] = cols
                j = k + 1
            elif toks[j].kind in ("word", "identifier") and not _choose_clause_at(toks, j, hi, rules) and (
                    not toks[j].cls.startswith("keyword.reserved")
                    or (j + 1 < hi and toks[j + 1].punct("(") and toks[j + 1].start == toks[j].end
                        and (toks[j].up or "") not in NOT_CALLS | SUBQUERY_STARTS)):  # JSON_TABLE(...)
                start = j
                parts = [_unquote(toks[j])]
                j += 1
                while j + 1 < hi and toks[j].text == rules.qualifier and toks[j + 1].kind in ("word", "identifier"):
                    parts.append(_unquote(toks[j + 1]))
                    j += 2
                if j < hi and toks[j].text == rules.qualifier:
                    break  # schema. being typed
                if j < hi and toks[j].punct("(") and toks[j].start == toks[j - 1].end:  # a table-valued function
                    k = _close(toks, depths, j)
                    ref = {"name": ".".join(parts), "kind": "function"}
                    j = k + 1
                else:
                    ref = {"name": ".".join(parts), "kind": "table"}
                    if len(parts) == 1 and parts[0].lower() in ctes:
                        ref["kind"] = "cte"
                        if ctes[parts[0].lower()] is not None:
                            ref["columns"] = ctes[parts[0].lower()]
                if start <= typing < j:
                    break
            else:
                break
            if cl.get("alias", True):
                a = j
                explicit = a < hi and toks[a].up == rules.alias
                if explicit:
                    a += 1
                if a < hi and a != typing and toks[a].kind in ("word", "identifier") \
                        and (toks[a].up or "") not in rules.not_alias \
                        and (explicit or not toks[a].cls.startswith("keyword.reserved")):
                    ref["alias"] = _unquote(toks[a])
                    j = a + 1
                    cols = _column_list(toks, depths, j, hi)  # AS x (a, b) renames the columns
                    if cols is not None:
                        ref["columns"] = cols
                        j = _close(toks, depths, j) + 1
            if ref["kind"] != "derived" or ref.get("alias"):
                out.append(ref)
            if not cl.get("list") or j >= hi or not toks[j].punct(","):
                break
            j += 1
        i = max(j, i + 1)
    return out


def _ctes(toks, depths, rules) -> dict[str, list[str] | None]:
    """CTE name -> columns (None: unknown), from WITH [RECURSIVE] name [(cols)] AS [[NOT] MATERIALIZED] (select)."""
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
            cols = _column_list(toks, depths, j, len(toks))
            if cols is not None:
                j = _close(toks, depths, j) + 1
            if j >= len(toks) or toks[j].up != rules.alias:
                break
            j = _skip(toks, j + 1, [["MATERIALIZED"], ["NOT", "MATERIALIZED"]], rules.qualifier)
            if j < len(toks) and toks[j].punct("("):
                k = _close(toks, depths, j)
                out[name] = cols if cols is not None else _select_columns(toks, depths, j + 1, k, rules)
                j = k + 1
            if j < len(toks) and toks[j].punct(","):
                j += 1
                continue
            break
    return out


def _name_parts(toks, i, end, rules) -> tuple[list[str], int]:
    """The parts of a name with qualifiers at i ('' for a part left out: db..p), and the index after it."""
    parts, part = [], None
    while i < end:
        t = toks[i]
        if t.text == rules.qualifier:
            parts.append(part or "")
            part = ""
        elif t.kind in ("word", "identifier") and not part and (part is not None or not parts):
            part = _unquote(t)
        else:
            break
        i += 1
    return ([*parts, part] if part is not None else parts), i


def _procedure_clause(toks, depths, clause, after, at, rules) -> dict:
    """What follows an opener with the slot procedure, read up to the cursor `at`. `end`: where the clause stops (`at` when
    the cursor is still in it). `state`: name (a procedure's name goes here), named (after it), argument (an argument
    begins), value (after `@parameter =`), done (after a value). Without `arguments`: name [(...)], with `list` more of
    them after commas. With `arguments`: [@status =] name[;number] [[@parameter =] value [OUTPUT | OUT]] {, ...}."""
    out = {"state": "name", "end": at, "parts": [], "argument": 0, "argument_name": None, "by_name": False}
    ended = lambda i: {**out, "state": None, "end": i}  # noqa: E731
    i = _skip(toks, after, rules.skip, rules.qualifier)
    if i >= at:
        return out
    if not clause.get("arguments"):
        while True:
            out["parts"], j = _name_parts(toks, i, at, rules)
            if j >= at and (not out["parts"] or out["parts"][-1] == ""):
                return out
            if j == i:
                return ended(i)
            i = j
            if i < at and toks[i].punct("("):
                i = _close(toks, depths, i) + 1
            if i >= at:
                return {**out, "state": "named"}
            if not (clause.get("list") and toks[i].punct(",")):
                return ended(i)
            i += 1
            if i >= at:
                return {**out, "parts": []}
    if toks[i].kind == "variable" and i + 1 < at and toks[i + 1].text == "=":
        i += 2
    if i < at and toks[i].kind == "variable":  # the name is in a variable
        out["parts"] = None
        i += 1
    else:
        if i < at and toks[i].kind == "word" and (toks[i].up == rules.alias or toks[i].cls.startswith("keyword.reserved")):
            return ended(i)
        out["parts"], j = _name_parts(toks, i, at, rules)
        if j >= at and (not out["parts"] or out["parts"][-1] == ""):
            return out
        if j == i:
            return ended(i)
        i = j
    if i + 1 < at and toks[i].text == ";" and toks[i + 1].kind == "number":
        i += 2
    while True:
        out["argument_name"] = None
        if i >= at:
            return {**out, "state": "argument"}
        if toks[i].kind == "variable" and i + 1 < at and toks[i + 1].text == "=":
            out["argument_name"], out["by_name"] = toks[i].text, True
            i += 2
            if i >= at:
                return {**out, "state": "value"}
        if toks[i].text in ("-", "+") and i + 1 < at and toks[i + 1].kind == "number":
            i += 1
        t = toks[i]
        if not (t.kind in ("variable", "string", "number", "identifier") or t.kind == "word"
                and (t.up in ("DEFAULT", "NULL") or not t.cls.startswith("keyword.reserved"))):
            return ended(i)
        i += 1
        if i < at and (toks[i].up or "") in ("OUTPUT", "OUT"):
            i += 1
        if i >= at:
            return {**out, "state": "done"}
        if not toks[i].punct(","):
            return ended(i)
        i += 1
        out["argument"] += 1


def _procedure_signature(specs, engine, version, parts, argument, argument_name=None) -> dict:
    """The signature of a procedure call; `signatures` for a system procedure whose parameters are known. SQL Server
    finds those of sys (sp_..., xp_...) also without a schema and under dbo."""
    from .objects import resolve_list

    out = {"function": parts[-1], "kind": "procedure", "argument": argument}
    if argument_name:
        out["argument_name"] = argument_name
    schema = parts[-2].lower() if len(parts) > 1 else ""
    if schema:
        out["schema"] = parts[-2]
    if len(parts) > 2 and parts[-3]:
        out["database"] = parts[-3]
    if engine == "sqlserver" and parts[-1].lower().startswith(("sp_", "xp_")) and schema in ("", "dbo"):
        schema = "sys"
    for o in (resolve_list(specs, engine, version) or {}).get("objects", []):
        if o["kind"] == "procedure" and o["name"].lower() == parts[-1].lower() and o.get("schema", "").lower() == schema \
                and "parameters" in o:
            out["signatures"] = [{"params": o["parameters"]}]
    return out | {"outer": []}


def _mark_calls(toks, rules) -> None:
    """Marks the '(' of every CALL name (...): a call also with a quoted name or a space before it."""
    for i in range(len(toks)):
        for seq, cl in rules.clauses:
            if seq == ["CALL"] and _match(toks, i, seq, rules.qualifier) is not None and _opener_ok(toks, i, cl, rules):
                parts, j = _name_parts(toks, i + 1, len(toks), rules)
                if parts and parts[-1] and j < len(toks) and toks[j].punct("("):
                    toks[j].called = parts


def _string_rule(toks, rules) -> dict | None:
    """The rule for a string literal that starts after these tokens (AT TIME ZONE '...', USE HINT ('...', '...'))."""
    for rule in rules.strings:
        n = len(toks)
        while rule.get("list") and n >= 2 and toks[n - 1].punct(",") and toks[n - 2].kind == "string":
            n -= 2
        k = n - len(rule["after"])
        if k >= 0 and _match(toks, k, rule["after"], rules.qualifier) == n:
            return rule
    return None


def _signature(specs, engine, version, toks, depths, cursor_index) -> tuple[dict | None, dict | None]:
    """The innermost call around the cursor (argument from 0; null where the call's own syntax separates its arguments
    with words such as FROM / FOR / AS) and the enclosing calls; with a curated form of the call (README, "Functions",
    "Forms") also `params`, the parameters at the cursor. Second value: what the forms allow at the cursor
    ({start: slots of parameters that may begin, continue: a parameter goes on, keywords: words that may come})."""
    from . import forms as fm
    from .functions import forms_for, resolve_list

    stack = []
    for i in range(cursor_index):
        t = toks[i]
        if t.punct("("):
            stack.append([toks[i - 1].text if _is_call(toks, i) else None, 0, False, i])
        elif t.punct(")") and stack:
            stack.pop()
        elif t.punct(",") and stack:
            stack[-1][1] += 1
        elif stack and (t.up or "") in KEYWORD_SEPARATORS and depths[i] == len(stack):
            stack[-1][2] = True
    if not stack or stack[-1][0] is None:
        return None, None
    calls = []
    for name, arg, kw, i in reversed(stack):
        if name and toks[i].called:  # CALL [schema.]name(
            calls.append(_procedure_signature(specs, engine, version, toks[i].called, None if kw else arg))
        elif name:
            calls.append({"function": name, "argument": None if kw else arg})
    for c in calls[1:]:  # the enclosing calls: their names and arguments only
        c.pop("signatures", None)
        c.pop("outer", None)
    if calls[0].get("kind") == "procedure":
        return {**calls[0], "outer": calls[1:]}, None
    doc = resolve_list(specs, engine, version)
    funcs = {f["name"].upper(): f for f in (doc or {}).get("functions", [])}
    inner = dict(calls[0])
    f = funcs.get(inner["function"].upper())
    if f:
        inner["signatures"] = f["signatures"]
    inner["outer"] = calls[1:]
    forms = [x for x in forms_for(specs, engine, version).get(inner["function"].upper(), [])
             if x["parsed"]["parens"] != "none"]
    if not forms:
        return inner, None
    units = call_units(toks, depths, stack[-1][3] + 1, cursor_index)
    params, info = [], {"start": [], "continue": False, "keywords": []}
    for form in forms:
        parts = fm.param_parts(form["parsed"])
        others = set().union(*(fm.keywords(x["parsed"]) for x in forms if x is not form)) - fm.keywords(form["parsed"])
        for c in fm.candidates(form["parsed"], units, form.get("values"), others):
            if c[0] == "param":
                part = parts[c[1]]
                p = {"name": c[1], "slot": part["slot"]}
                if c[1] in form.get("values", {}):
                    p["values"] = form["values"][c[1]]
                if p not in params:
                    params.append(p)
                if c[2] == "start":
                    info["start"].append(part["slot"])
                else:
                    info["continue"] = True
            elif c[0] == "keyword" and c[1] not in info["keywords"]:
                info["keywords"].append(c[1])
    if params:
        inner["params"] = params
    return inner, (info if params or info["keywords"] else None)


def call_units(toks, depths, start, end) -> list[tuple[str, str]]:
    """The units forms match (README, "Functions", "Forms"): one per token from start to end at the call's level, a
    parenthesised group as one; words of a qualified name are no keywords."""
    units, k = [], start
    while k < end:
        t = toks[k]
        if t.punct("("):
            units.append(("group", ""))
            k = _close(toks, depths, k) + 1
            continue
        qualified = (k > 0 and toks[k - 1].text == ".") or (k + 1 < len(toks) and toks[k + 1].text == ".")
        if (t.kind == "word" or (t.kind == "identifier" and t.text[:1].isalpha())) and not qualified:
            units.append(("word", t.up or t.text.upper()))
        elif t.kind in ("punctuation", "operator") or t.cls == "operator":
            units.append(("punct", t.text))
        else:
            units.append(("other", t.text))
        k += 1
    return units


def example_mismatches(specs, engine: str, version: str, name: str, form: dict, statements: list[str]) -> list[str]:
    """Calls of `name` in the statements whose arguments do not fit the form (every call must reach its ')')."""
    from . import forms as fm

    out = []
    parsed = fm.parse(form["text"])
    if parsed["parens"] == "none":
        return out
    for sql in statements:
        toks = _tokens(specs, engine, version, sql)
        depths = _depths(toks)
        for k in range(len(toks) - 1):
            if (toks[k].up or toks[k].text.upper()) == name.upper() and toks[k + 1].punct("(") \
                    and toks[k + 1].start == toks[k].end:
                close = _close(toks, depths, k + 1)
                units = call_units(toks, depths, k + 2, close)
                if ("punct", ")") not in fm.candidates(parsed, units, form.get("values")):
                    out.append(sql)
    return out


SLOT_OF_PARAM = {"expression": EXPRESSION, "list": EXPRESSION, "type": ["type"], "keyword": ["keyword"],
                 "name": ["new-name"], "unknown": ["unknown"]}
SLOT_ORDER = ["column", "function", "keyword", "type", "relation", "table", "schema", "new-name", "new-alias", "unknown"]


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


def _resolve_qualifier(q: str, rels: list[dict]) -> dict | None:
    """Aliases first, then names of relations without an alias (UPDATE x ... FROM t x: x is t)."""
    for r in rels:
        if (r.get("alias") or "").lower() == q.lower():
            return r
    for r in rels:
        if not r.get("alias") and r.get("name") and r["name"].split(".")[-1].lower() == q.lower():
            return r
    return None


def _expression_start(last: Tok, rules: _Rules) -> bool:
    """After this token an expression starts: a comma, '(', an operator, a keyword other than the alias keyword."""
    return (last.punct(",") or last.punct("(") or last.cls == "operator" or last.kind == "operator"
            or (last.cls.startswith("keyword") and last.up != rules.alias))


def _complete_procedure(specs, engine, version, rules, toks, depths, clause, after, ci, answer) -> None:
    """After EXEC / CALL / DROP PROCEDURE: the name of a procedure, then the arguments of EXEC."""
    call = _procedure_clause(toks, depths, clause, after, ci, rules)
    parts = call["parts"]
    if call["state"] == "name":
        answer["slots"] = ["procedure"]
        if parts:  # the parts before the one at the cursor
            answer["qualifier"] = {"text": parts[-2], "relation": None}
            if len(parts) > 2 and parts[-3]:
                answer["qualifier"]["database"] = parts[-3]
        return
    begins = call["state"] == "argument"
    answer["slots"] = (["argument"] if call["by_name"] else ["argument", "keyword"]) if begins else ["keyword"]
    if clause.get("arguments") and parts:
        answer["signature"] = _procedure_signature(specs, engine, version, parts,
                                                   None if call["by_name"] else call["argument"], call["argument_name"])


def _named_argument(specs, engine, version, rules, text, base, start, end, answer) -> dict:
    """A variable being typed (text start..end) where an argument of EXEC begins: also the name of a parameter
    (EXEC sp_who @loginame = ...); elsewhere the answer stays empty."""
    toks = _tokens(specs, engine, version, text[:start])
    depths = _depths(toks)
    level = (depths[-1] + (1 if toks[-1].punct("(") else 0)) if toks else 0
    lo = next((k + 1 for k in range(len(toks) - 1, -1, -1) if toks[k].punct("(") and depths[k] == level - 1), 0) if level else 0
    found = _choose_clause(toks, depths, lo, len(toks), level, rules)
    if found and found[0].get("arguments"):
        if _procedure_clause(toks, depths, found[0], found[1], len(toks), rules)["state"] == "argument":
            answer["clause"], answer["opener"] = found[0], found[2]
            _complete_procedure(specs, engine, version, rules, toks, depths, found[0], found[1], len(toks), answer)
            answer["slots"] = ["argument"]
            answer["replace"] = {"start": base + start, "end": base + end, "text": text[start:end]}
    return answer


def complete(specs: Specs, engine: str, version: str, sql: str, offset: int) -> dict:
    """The answer at a character offset of `sql` (the replace range in characters of `sql` too; `to_bytes` converts it
    to UTF-8 bytes as the other show kinds and the fixtures report offsets)."""
    from .context import rules_for

    offset = max(0, min(offset, len(sql)))
    rules = _Rules(rules_for(specs, engine) or {})
    text, base = _unit(specs, engine, version, sql, offset)
    pos = offset - base
    answer = {"slots": ["unknown"], "qualifier": None, "relations": [], "ctes": [],
              "replace": {"start": offset, "end": offset, "text": ""}, "signature": None, "clause": None, "opener": None}
    # inside a string, a comment, a number or a variable: nothing to complete (a quoted name being typed is fine)
    for c in _classified(specs, engine, version, text) if text else []:
        t = c.token
        if t.kind == "identifier":
            if t.name_end is not None and t.name_end < pos < t.end:  # in UESCAPE '!' after the name
                answer["slots"] = []
                return answer
            continue
        inside = t.start < pos < t.end or (pos == t.end and (
            t.unterminated or c.cls == "comment.line" and not text[t.start:t.end].endswith("\n")))
        if inside and (c.cls in ("string", "unterminated", "number") or c.cls.startswith("comment.")):
            answer["slots"] = []
            literal = STRING_START.match(text, t.start, t.end)
            quote = literal.end() - 1 if literal else -1
            if literal and pos > quote:
                rule = _string_rule([x for x in _tokens(specs, engine, version, text) if x.end <= t.start], rules)
                if rule:  # the whole content is replaced; of an open string (one with a line break ends at a later
                    # quote that is not its own) only what stands before the cursor
                    end = pos if t.unterminated or "\n" in text[t.start:t.end] else t.end - 1
                    answer["slots"], answer["opener"] = [rule["slot"]], rule["after"]
                    answer["replace"] = {"start": base + quote + 1, "end": base + end, "text": text[quote + 1:end]}
            return answer
        if t.start < pos <= t.end and t.kind in ("variable", "parameter"):
            answer["slots"] = []
            return _named_argument(specs, engine, version, rules, text, base, t.start, t.end, answer)
    # a variable prefix (@, @@) typed without its name yet
    if pos and not text[pos - 1].isspace():
        probe = next((t for t in _tokens(specs, engine, version, text[:pos] + "x") if t.start < pos < t.end), None)
        if probe is not None and probe.kind in ("variable", "parameter"):
            answer["slots"] = []
            return _named_argument(specs, engine, version, rules, text, base, probe.start, pos, answer)
    toks = _tokens(specs, engine, version, text)
    _mark_calls(toks, rules)
    current = next((k for k, t in enumerate(toks) if t.start < pos <= t.end and t.kind in ("word", "identifier")), None)
    if current is not None:
        answer["replace"] = {"start": base + toks[current].start, "end": base + toks[current].end,
                             "text": toks[current].text}
    ci = current if current is not None else next((k for k, t in enumerate(toks) if t.start >= pos), len(toks))
    depths = _depths(toks)
    answer["signature"], form_info = _signature(specs, engine, version, toks, depths, ci)
    if not toks[:ci] or toks[ci - 1].kind == "terminator":
        answer["slots"] = ["keyword"]
        return answer

    level = (depths[ci - 1] + (1 if toks[ci - 1].punct("(") else 0)) if ci else 0
    lo = next((k + 1 for k in range(ci - 1, -1, -1) if toks[k].punct("(") and depths[k] == level - 1), 0) if level else 0
    hi = next((k for k in range(ci, len(toks)) if toks[k].punct(")") and depths[k] == level - 1), len(toks)) if level \
        else len(toks)
    ctes = _ctes(toks, depths, rules)
    answer["ctes"] = [{"name": n, **({"columns": c} if c is not None else {})} for n, c in ctes.items()]
    # relations in scope: the cursor's branch of its level, then the enclosing levels, except across a derived table
    # (a subquery in FROM sees outer tables only with LATERAL) and never the derived table itself
    rels, l, h, at = [], lo, hi, ci
    while True:
        opener = _opener_of(toks, l)
        if not (opener is not None and _is_call(toks, opener)):  # no clauses inside a call: EXTRACT(x FROM d)
            b_lo, b_hi = _branch(toks, depths, l, h, at, rules)
            for r in _relations(toks, depths, b_lo, b_hi, rules, ctes, -1 if current is None else current):
                if r not in rels and not (r.get("span") and r["span"][0] < ci <= r["span"][1]):
                    rels.append(r)
        if opener is None:
            break
        before = toks[opener - 1] if opener else None
        lateral = before is not None and before.up == rules.lateral
        derived = before is not None and ((before.up or "") in ("FROM", "JOIN", "APPLY") or before.punct(",") or lateral)
        if derived and not lateral:
            break
        outer = depths[opener]
        at = opener
        l = next((k + 1 for k in range(opener - 1, -1, -1) if toks[k].punct("(") and depths[k] == outer - 1), 0) \
            if outer else 0
        h = next((k for k in range(opener, len(toks)) if toks[k].punct(")") and depths[k] == outer - 1), len(toks)) \
            if outer else len(toks)
    # an INSERT target is not visible in the SELECT that fills it
    filling = next((k for k in range(lo, ci) if (toks[k].up or "") in ("SELECT", "WITH") and depths[k] == level
                    and any(toks[m].up == "INTO" for m in range(lo, k))), None)
    if filling is not None:
        names = {_unquote(toks[m + 1]).lower() for m in range(lo, filling) if toks[m].up == "INTO" and m + 1 < len(toks)}
        rels = [r for r in rels if not (r["kind"] == "table" and (r.get("name") or "").lower() in names
                                        and not r.get("alias"))]
    # T-SQL UPDATE x ... FROM t x: the target x is the alias, not a table
    aliases = {(r.get("alias") or "").lower() for r in rels if r.get("alias")}
    rels = [r for r in rels if not (r["kind"] == "table" and not r.get("alias")
                                    and (r.get("name") or "").lower() in aliases)]
    for r in rels:
        r.pop("span", None)
    answer["relations"] = rels

    prev = [k for k in range(lo, ci) if depths[k] == level]
    found = _choose_clause(toks, depths, lo, ci, level, rules)
    clause, after, seq = found if found else (None, None, None)
    if clause:
        answer["clause"] = clause
        answer["opener"] = seq

    if clause and clause["slot"] == "procedure":
        _complete_procedure(specs, engine, version, rules, toks, depths, clause, after, ci, answer)
        return answer

    # a qualifier: name '.' before the cursor
    if len(prev) >= 2 and toks[prev[-1]].text == rules.qualifier and toks[prev[-2]].kind in ("word", "identifier"):
        q = _unquote(toks[prev[-2]])
        items = [k for k in prev if after is not None and k >= after]
        if clause and clause["slot"] == "relation" and (len(items) <= 2 or toks[items[-3]].punct(",")):
            answer["qualifier"] = {"text": q, "relation": None}  # FROM schema.| : the tables of that schema
            answer["slots"] = ["relation"]
            return answer
        rel = _resolve_qualifier(q, rels)
        answer["qualifier"] = {"text": q, "relation": rel}
        answer["slots"] = ["column"] if rel else ["table", "column", "function"]
        return answer

    # a type position of the context rules: a type spelling placed at the cursor is classed type there
    word = _placeholder_type(specs, engine, version)
    if word:
        cut = toks[current].start if current is not None else pos
        probe = text[:cut] + f" {word} " + text[(toks[current].end if current is not None else pos):]
        marker = next((t for t in _tokens(specs, engine, version, probe) if t.start == cut + 1), None)
        if marker is not None and marker.cls == "type":
            answer["slots"] = ["type"]
            return answer

    opener = _opener_of(toks, lo) if level else None
    if opener is not None and _is_call(toks, opener):
        clause = None  # FROM in TRIM(... FROM x), EXTRACT(... FROM x) is an argument separator, no clause
        answer["clause"] = answer["opener"] = None
    if opener is not None and clause is None:
        name_before = opener >= 1 and toks[opener - 1].kind in ("word", "identifier")
        # a routine's parameter list: a new parameter name, after it its type
        if name_before and opener >= 2 and (toks[opener - 2].up or "") in ("FUNCTION", "PROCEDURE"):
            answer["slots"] = ["new-name"] if not prev or toks[prev[-1]].punct(",") else (
                ["type"] if len(prev) == 1 or toks[prev[-2]].punct(",") else ["unknown"])
            return answer
        # a column list after a relation name: INSERT INTO t (, CREATE INDEX i ON t (, REFERENCES t (
        k = opener - 1
        while k >= 2 and toks[k - 1].text == rules.qualifier:
            k -= 2
        if name_before and not _is_call(toks, opener) and k >= 1 and (toks[k - 1].up or "") in ("INTO", "ON", "REFERENCES"):
            answer["slots"] = ["column"] if not prev or toks[prev[-1]].punct(",") else ["keyword"]
            return answer
        # inside a call's parentheses: an argument (USING: a character set, unknown)
        if _is_call(toks, opener):
            last = toks[prev[-1]] if prev else None
            answer["slots"] = ["unknown"] if last is not None and last.up == "USING" else (
                EXPRESSION if last is None or _expression_start(last, rules) else ["keyword"])
            if form_info:  # a curated form: the slots of the parameters that may begin here, keywords that may come
                slots = [x for sl in form_info["start"] for x in SLOT_OF_PARAM[sl]]
                slots += answer["slots"] if form_info["continue"] else []
                slots += ["keyword"] if form_info["keywords"] else []
                slots = sorted(set(slots), key=SLOT_ORDER.index)
                answer["slots"] = [x for x in slots if x != "unknown"] or slots
            return answer
        # plain parentheses (not a subquery): the expression clause around them goes on
        if not (lo < len(toks) and (toks[lo].up or "") in SUBQUERY_STARTS):
            outer_lo = next((m + 1 for m in range(opener - 1, -1, -1) if toks[m].punct("(") and depths[m] == level - 2),
                            0) if level > 1 else 0
            around = _choose_clause(toks, depths, outer_lo, opener, level - 1, rules)
            if around and around[0]["slot"] == "expression":
                answer["clause"], answer["opener"] = around[0], around[2]
                last = toks[prev[-1]] if prev else None
                answer["slots"] = EXPRESSION if last is None or _expression_start(last, rules) else ["keyword"]
                return answer

    if clause is None:
        return answer
    skipped = _skip(toks, after, rules.skip, rules.qualifier)
    items = [k for k in prev if k >= skipped]
    last = toks[items[-1]] if items else None
    if any((toks[k].up or "") in rules.stop for k in [m for m in prev if m >= after]) and skipped == after:
        return answer  # the clause ended with a word the rules do not describe (LIMIT, OFFSET, TOP): unknown
    if any((toks[k].up or "") in rules.stop for k in items):
        return answer
    slot = clause["slot"]
    if slot == "relation":
        if any((toks[k].up or "") in rules.not_alias for k in items):
            pass  # the table references ended with a clause the rules do not describe: unknown
        elif last is None or last.punct(","):
            answer["slots"] = ["relation"]
        elif not clause.get("alias", True):
            if len(items) == 1 or (len(items) >= 3 and toks[items[-2]].text == rules.qualifier
                                   and all(toks[m].text == rules.qualifier or toks[m].kind in ("word", "identifier")
                                           for m in items)):
                answer["slots"] = ["keyword"]
        elif last.up == rules.alias:
            answer["slots"] = ["new-alias"]
        elif len(items) == 1 or toks[items[-2]].text in (",", rules.qualifier) or last.punct(")"):
            answer["slots"] = ["new-alias", "keyword"]
        else:
            answer["slots"] = ["keyword"]
    elif slot == "expression":
        if last is None or _expression_start(last, rules):
            answer["slots"] = EXPRESSION
        elif last.up == rules.alias:
            answer["slots"] = ["new-alias"]
        else:
            answer["slots"] = ["keyword"]
    elif slot == "column":
        answer["slots"] = ["column"] if last is None or last.punct(",") else ["keyword"]
    elif slot == "new-name":
        answer["slots"] = ["new-name"] if last is None else ["unknown"]
    return answer


def complete_marked(specs: Specs, engine: str, version: str, sql_with_cursor: str, marker: str = CURSOR) -> dict:
    """complete() for a statement with the cursor written as `marker` (the first one)."""
    offset = sql_with_cursor.index(marker)
    return complete(specs, engine, version, sql_with_cursor[:offset] + sql_with_cursor[offset + len(marker):], offset)


def grammar_at(specs: Specs, engine: str, version: str, sql: str, offset: int, answer: dict) -> dict | None:
    """What the grammars expect at the cursor (README, "Completion", "From the grammar"), for the answer of
    `complete`; None inside strings, comments, numbers and variables and where no grammar takes the text before."""
    from .diagnostics import expected_after

    if not answer["slots"] or answer["slots"][0] in ("time-zone", "use-hint") or answer["replace"]["text"].startswith("@"):
        return None
    text, base = _unit(specs, engine, version, sql, max(0, min(offset, len(sql))))
    at = answer["replace"]["start"] if answer["replace"]["text"] else offset
    return expected_after(specs, engine, version, text[:max(at - base, 0)])


def public(answer: dict, sql: str) -> dict:
    """The answer as show / consumers see it: the replace range in UTF-8 bytes of the whole input, without internals."""
    r = answer["replace"]
    out = {k: v for k, v in answer.items() if k not in ("clause", "opener")}
    out["replace"] = {**r, "start": len(sql[:r["start"]].encode()), "end": len(sql[:r["end"]].encode())}
    return out


# --- the corpus (tests/completion) --------------------------------------------------------------------------------

def render(answer: dict) -> dict:
    """The answer in the corpus' compact form (schemas/completion.schema.json)."""
    def rel(r):
        text = (r.get("name") or "(derived)") + (f" AS {r['alias']}" if r.get("alias") else "")
        if r["kind"] in ("cte", "function"):
            text += f" [{r['kind']}]"
        if r.get("columns") is not None:
            text += f" ({', '.join(r['columns'])})"
        return text
    q = answer["qualifier"]
    sig = answer["signature"]

    def arg(c):
        text = f"{c['function']}#{c.get('argument_name') or ('?' if c['argument'] is None else c['argument'])}"
        if c.get("kind") == "procedure":
            text = "procedure " + (f"{c['database']}.{c.get('schema', '')}." if c.get("database") else
                                   f"{c['schema']}." if c.get("schema") else "") + text
        return text + (":" + "|".join(p["name"] for p in c["params"]) if c.get("params") else "")
    return {
        "slots": answer["slots"],
        "qualifier": (f"{q['database']}." if q.get("database") else "") + q["text"] if q else None,
        "qualifier_relation": ((q["relation"].get("alias") if q["relation"].get("kind") in ("derived", "function")
                                else q["relation"].get("name")) if q and q["relation"] else None),
        "relations": [rel(r) for r in answer["relations"]],
        "ctes": [c["name"] + (f" ({', '.join(c['columns'])})" if "columns" in c else "") for c in answer["ctes"]],
        "replace": answer["replace"]["text"],
        "signature": (arg(sig) + (" in " + ", ".join(arg(o) for o in sig["outer"]) if sig["outer"] else "")
                      if sig else None),
        "parameters": ([p["name"] for p in sig["signatures"][0]["params"]]
                       if sig and sig.get("kind") == "procedure" and sig.get("signatures") else None),
    }


def case_applies(case: dict, engine: str, version: str) -> bool:
    from .specs import in_range

    rng = case.get("engines")
    return rng is None or (engine in rng and in_range(version, rng[engine]))


def check_case(specs: Specs, case: dict, engine: str, version: str, used: set | None = None) -> list[str]:
    a = complete_marked(specs, engine, version, case["sql"], case.get("cursor", CURSOR))
    if used is not None and a.get("opener"):
        used.add(id(a["opener"]))
    got = render(a)
    if {"names", "words", "not_words"} & set(case["expect"]):
        got |= grammar_parts(specs, engine, version, case, a)
        for key in ("words", "not_words"):  # only these are compared, in the order of the case
            want = case["expect"].get(key, [])
            got[key] = [w for w in want if (w in got["all_words"]) == (key == "words")]
    return [f"{case['sql']!r} on {engine} {version}: {k} is {got[k]!r}, expected {v!r}"
            for k, v in case["expect"].items() if got[k] != v]


def grammar_parts(specs: Specs, engine: str, version: str, case: dict, answer: dict) -> dict:
    """The grammar's answer in the corpus' form: `names` (the roles of the names that fit), and all words and signs."""
    from .ebnf import NAMES

    marker = case.get("cursor", CURSOR)
    offset = case["sql"].index(marker)
    got = grammar_at(specs, engine, version, case["sql"].replace(marker, "", 1), offset, answer)
    if got is None:
        return {"names": None, "all_words": []}
    return {"names": sorted({x.split(":")[-1] for x in got["expected"] if x.split(":")[0] in NAMES}),
            "all_words": [x[1:-1] for x in got["expected"] if x[0] in "'\""]}


def completed_sql(specs: Specs, engine: str, version: str, case: dict, text: str) -> str:
    """The statement with `text` at the cursor (in place of the word being typed)."""
    marker = case.get("cursor", CURSOR)
    offset = case["sql"].index(marker)
    sql = case["sql"][:offset] + case["sql"][offset + len(marker):]
    a = complete(specs, engine, version, sql, offset)
    start, end = (a["replace"]["start"], a["replace"]["end"]) if a["replace"]["text"] else (offset, offset)
    return sql[:start] + text + sql[end:]
