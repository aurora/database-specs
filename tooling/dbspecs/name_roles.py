"""The name roles of the grammars against a real server (README, "Name roles"): in a valid example one name becomes
`zz_missing`, and the server says what it misses there - a column, a table, a window, ... `dbspecs name-roles` collects a set of
such cases in which every role of the dml and query grammars occurs (tests/name-roles/<engine>.yaml); `validate` compares the
roles offline, `test` asks the server again."""

from __future__ import annotations

import itertools
import re
import zlib
from collections import Counter
from dataclasses import replace
from pathlib import Path

import yaml

from .ebnf import Grammar, Tok, name_leaves
from .errors import mark, parse_case
from .specs import ROOT, Specs, in_range
from .syntax import (engine_keywords, examples_for, fragment_tokens, lexical_for, reserved_words, server_sql,
                     versioned_grammar)

DIR = ROOT / "tests" / "name-roles"
AREAS = ("dml", "query")  # the areas whose grammars give every name a role (the others: roadmap syntax.identifier-roles)
MISSING = "zz_missing"
# the newest target of each engine whose server may be asked with changed statements
TARGETS = {"mysql": "mysql-9", "mariadb": "mariadb-12", "postgresql": "postgresql-18", "sqlserver": "sqlserver-2022",
           "sqlite": "sqlite-3.46", "manticore": "manticore", "sphinx": "sphinx-3"}
_cache: dict[int, tuple[Grammar, Grammar]] = {}
TRIES = 8  # statements per role that may fail to get a clear answer

# statements that are not sent with a changed name: they stop or block a server, wait, or change its settings
SKIP = re.compile(r"@@system|%|\bMOD\b|FACTORS|ANNOTS|SNIPPETS|\.@table|PREDICT|BULK|STDIN|STDOUT|sp_configure|RECONFIGURE|DBCC|"
                  r"HYBRID|SLEEP|WAITFOR|KILL|SHUTDOWN|JOIN.*HAVING|ANY\(|ranker|EXPLAIN", re.I | re.S)

# what the server misses, by its message; the first pattern that matches
MESSAGES = [(re.compile(p), frozenset(k.split())) for p, k in (
    (rf"(?i)(?:database|schema) ['\"`]?{MISSING}", "schema database"),
    (rf"attribute '{MISSING}", "column"),
    (rf"{MISSING}[`\"]?\.[\w`\"*]", "schema alias table database"),
    (rf"(?:procedure|function) [^(]*\(.*{MISSING}.*=>", "parameter"),
    (r"(?:no|have) column|using column|no column named", "column"),
    (rf"Unknown column|no such column|Invalid column name|column .*{MISSING}.* does not exist|unknown column|no field|bad column", "column field"),
    (r"missing FROM-clause|Unresolved table name|could not be bound|The column prefix", "alias table"),
    (rf"Table '.*{MISSING}' doesn't exist|relation .*{MISSING}.* does not exist|no such table|Invalid object name|"
     rf"unknown local (?:table|index)|table '{MISSING}' absent|(?i:unknown table)|(?i:no such index) '|No such table",
     "table alias function sequence"),
    (r"[Uu]nknown database", "schema database"),
    (r"(?i)function .* does not exist|no such function|not a recognized built-in|Cannot find either column|unknown function", "function"),
    (r"(?i)procedure .* does not exist|Could not find stored procedure|no such built-in procedure", "procedure"),
    (r"(?i)not a recognized \w+ option", "option"),
    (r"Key 'zz|no such index|Index 'zz|index .* does not exist", "index"),
    (r"Unknown partition", "partition"),
    (r"character set|CHARSET", "charset"),
    (r"[Cc]ollation", "collation"),
    (rf"type .*{MISSING}.* does not exist|Cannot find data type|Type zz", "type"),
    (r"cursor", "cursor"),
    (r"[Ww]indow", "window"),
    (r"system variable|[Uu]ndeclared variable|Must declare|no such variable", "variable"),
    (r"constraint .* does not exist", "constraint"),
    (r"SEQUENCE", "sequence"),
    (r"Period", "object"),
)]


def missing(message: str) -> frozenset | None:
    """The kinds of name the message can mean; None when it does not say."""
    text = re.split(r" LINE \d|DB-Lib| HINT:|; check the manual| near ", " ".join(message.split()))[0]
    if MISSING not in text:
        return None
    return next((kinds for pattern, kinds in MESSAGES if pattern.search(text)), None)


def _numbered(grammar: Grammar) -> Grammar:
    """The grammar with every role marked by the place that gives it (`column#set_list.0`), so that two references to
    one rule are two places."""
    if id(grammar) in _cache:
        return _cache[id(grammar)][1]

    def give(n, where: str, count):
        kind = n[0]
        if kind == "ref":
            return (*n[:2], f"{n[2]}#{where}.{next(count)}") if len(n) > 2 else n
        if kind in ("seq", "alt"):
            return (kind, [give(c, where, count) for c in n[1]])
        if kind in ("opt", "star", "plus"):
            return (kind, give(n[1], where, count))
        if kind == "minus":
            return (kind, give(n[1], where, count), n[2])
        return n

    # a rule of query.expressions is the same place in every grammar that uses it
    rules = {name: give(body, f"{name}~{zlib.crc32(repr(body).encode()):x}", itertools.count())
             for name, body in grammar.rules.items()}
    out = replace(grammar, rules=rules, _roles=None)
    _cache[id(grammar)] = (grammar, out)  # keeps the grammar alive: id() stays unique
    return out


def _context(specs: Specs, syn_id: str, engine: str, version: str):
    return (versioned_grammar(specs, syn_id, engine, version), specs.get("syntax", syn_id)["grammars"][engine]["start"],
            reserved_words(engine, version), engine_keywords(engine, version))


def _tokens(specs: Specs, syn_id: str, engine: str, version: str, sql: str) -> list[Tok]:
    return fragment_tokens(specs.get("syntax", syn_id)["grammars"][engine], sql, lexical_for(specs, engine), version)


def _places(specs: Specs, syn_id: str, engine: str, version: str, tokens: list[Tok], index: int) -> dict[tuple, str]:
    """The places of the grammar that can take the token, each with its role (a name without one: its built-in)."""
    grammar, start, reserved, every = _context(specs, syn_id, engine, version)
    found = name_leaves(_numbered(grammar), start, tokens, index, reserved, every)
    return {(key, *n[1:]): n[2].split("#")[0] if len(n) > 2 else n[1] for key, n in found.items()}


def roles_at(specs: Specs, syn_id: str, engine: str, version: str, marked: str) -> list[str] | None:
    """The roles of the name marked with « » (a name without one: its built-in); None when nothing takes it."""
    sql, rng = parse_case(marked)
    tokens = _tokens(specs, syn_id, engine, version, sql)
    index = next((i for i, t in enumerate(tokens) if rng and t.start == rng[0]), None)
    if index is None:
        return None
    return sorted(set(_places(specs, syn_id, engine, version, tokens, index).values())) or None


def _specs_of(specs: Specs, engine: str, version: str) -> list[str]:
    return [sid for sid, d in sorted(specs.docs["syntax"].items()) if sid.split(".")[0] in AREAS
            and (g := d["grammars"].get(engine)) and not g.get("lexical") and in_range(version, g)
            and sid != "query.optimizer-hints"]


def _example(specs: Specs, syn_id: str, engine: str, version: str, sql: str) -> dict | None:
    return next((ex for _, ex in examples_for(specs.get("syntax", syn_id), engine, version) if ex["sql"] == sql), None)


def _ask(specs: Specs, server, syn_id: str, example: dict, ranges: list[tuple[int, int]]) -> list[str]:
    """The server's message for the example with the name at each range missing ("" when it runs)."""
    from .runner import _cleanup, _exec_all, _statements

    syn, engine, version = specs.get("syntax", syn_id), server.engine, server.version
    out = []
    try:
        with server.connect() as conn:
            _exec_all(conn, _statements(syn.get("setup", {}).get(engine), version)
                      + _statements(example.get("setup", {}).get(engine), version))
            for a, b in ranges:
                sql = example["sql"][:a] + MISSING + example["sql"][b:]
                try:
                    _exec_all(conn, [server_sql(specs, syn_id, engine, sql, version)])
                    out.append("")
                except Exception as exc:
                    out.append(str(exc) or type(exc).__name__)
                    if engine == "postgresql":
                        conn.rollback()
    finally:
        # SELECT ... INTO zz_missing creates it: the next statements must miss it again
        made = [f"DROP TABLE IF EXISTS {MISSING}"] if "" in out else []
        _cleanup(server, made + _statements(syn.get("cleanup", {}).get(engine), version))
    return out


def _evidence(roles: list[str], message: str) -> list[str] | str | None:
    """What a case keeps of the server's answer: the roles it confirms, `runs` for a new name; None: it says nothing."""
    if not message:
        return "runs" if all(r.startswith("new-") for r in roles) else None
    kinds = missing(message)
    return None if kinds is None else sorted(kinds & set(roles))


def generate(specs: Specs, server, log=print) -> dict:
    """Cases in which every name of the grammars is taken at least once, with the server's answer where it gives one."""
    engine, version = server.engine, server.version
    places = []  # (not asked, length, spec, example, token, places)
    seen: Counter = Counter()
    reserved = reserved_words(engine, version) or set()
    for sid in _specs_of(specs, engine, version):
        for _, ex in examples_for(specs.get("syntax", sid), engine, version):
            if ex["expect"] == "invalid" or ex.get("gap"):
                continue
            asked = ex["expect"] == "valid" and not SKIP.search(ex["sql"])
            try:
                tokens = _tokens(specs, sid, engine, version, ex["sql"])
            except ValueError:
                continue
            for i, t in enumerate(tokens):
                if t.kind not in ("word", "qident") or t.kind == "word" and t.text.upper() in reserved:
                    continue
                around = (sid, *(x.text.upper() if x.kind != "qident" else "q" for x in tokens[max(0, i - 3):i]),
                          tokens[i + 1].text.upper() if i + 1 < len(tokens) else "")
                if seen[around, asked] >= 2:
                    continue
                seen[around, asked] += 1
                if (found := _places(specs, sid, engine, version, tokens, i)):
                    places.append((not asked, len(ex["sql"]), sid, ex, t, found))
    places.sort(key=lambda p: (p[0], p[1], p[2], p[3]["sql"], p[4].start))
    tries: Counter = Counter()
    sure, unsure, cases, doubts = set(), {}, [], []
    todo: dict[tuple, list] = {}
    for p in places:
        todo.setdefault((p[2], p[3]["sql"]), []).append(p)
    for group in todo.values():
        wanted = [p for p in group if any(k not in sure and tries[k] < TRIES for k in p[5])]
        if not wanted:
            continue
        hidden, _, sid, ex, _, _ = wanted[0]
        if hidden:  # not valid or not to be sent: only the roles are recorded
            for p in wanted:
                case = {"syntax": sid, "sql": mark(ex["sql"], (p[4].start, p[4].end)), "roles": sorted(set(p[5].values()))}
                for k in p[5]:
                    unsure.setdefault(k, case)
            continue
        try:
            messages = _ask(specs, server, sid, ex, [(p[4].start, p[4].end) for p in wanted])
        except Exception as exc:
            log(f"{sid}: {ex['sql']!r}: {str(exc)[:150]}")
            continue
        for (*_, t, found), message in zip(wanted, messages):
            roles = sorted(set(found.values()))
            case = {"syntax": sid, "sql": mark(ex["sql"], (t.start, t.end)), "roles": roles}
            got = _evidence(roles, message)
            tries.update(list(found))
            if got == []:
                doubts.append(f"{case['sql']}: {', '.join(roles)} - {' '.join(message.split())[:160]}")
            elif got is not None:
                shown = {k for k, role in found.items() if got == "runs" or role in got}
                if shown - sure:
                    cases.append(case | {"server": got})
                    sure |= shown
            for k in found:
                unsure.setdefault(k, case)
    for k, case in unsure.items():  # no message that says it: the role is only recorded
        if k not in sure and not any((c["syntax"], c["sql"]) == (case["syntax"], case["sql"]) for c in cases):
            cases.append(case)
    cases.sort(key=lambda c: (c["syntax"], c["sql"]))
    return {"doc": {"id": engine, "engine": engine, "target": server.target["id"], "version": version, "cases": cases},
            "doubts": doubts, "names": len(unsure), "confirmed": len(sure)}


def write(doc: dict) -> Path:
    path = DIR / f"{doc['engine']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Generated by `uv run dbspecs name-roles` from the examples and a real server - do not edit.\n"
                    + yaml.safe_dump(doc, sort_keys=False, width=160, allow_unicode=True, default_flow_style=None), encoding="utf-8")
    return path


def problems(specs: Specs, doc: dict) -> list[str]:
    """validate: the grammars give the marked names these roles, and the examples still exist."""
    engine, version = doc["engine"], doc["version"]
    out = []
    for case in doc["cases"]:
        where = f"{case['sql']!r} ({case['syntax']})"
        sql = parse_case(case["sql"])[0]
        if case["syntax"] not in specs.docs["syntax"] or _example(specs, case["syntax"], engine, version, sql) is None:
            out.append(f"{where}: no such example any more")
            continue
        if (got := roles_at(specs, case["syntax"], engine, version, case["sql"])) != case["roles"]:
            out.append(f"{where}: the grammar gives the name the roles {got}, expected {case['roles']}")
    return [f"{p} (after an intended change: dbspecs name-roles --target {doc['target']})" for p in out]


def server_problems(specs: Specs, server, doc: dict) -> list[str]:
    """test: the server still misses what the case says."""
    groups: dict[tuple, list] = {}
    for case in doc["cases"]:
        if "server" in case:
            groups.setdefault((case["syntax"], parse_case(case["sql"])[0]), []).append(case)
    out = []
    for (sid, sql), cases in groups.items():
        example = _example(specs, sid, server.engine, server.version, sql)
        if example is None:
            continue  # validate reports it
        for case, message in zip(cases, _ask(specs, server, sid, example, [parse_case(c["sql"])[1] for c in cases])):
            if (got := _evidence(case["roles"], message)) != case["server"]:
                out.append(f"{case['sql']!r}: the server confirms {got}, expected {case['server']} ({' '.join(message.split())[:120]})")
    return out


__all__ = ["AREAS", "TARGETS", "generate", "missing", "problems", "roles_at", "server_problems", "write"]
