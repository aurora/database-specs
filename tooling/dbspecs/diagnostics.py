"""Syntax diagnostics (README, "Syntax diagnostics"): what the grammar of a statement says about it - where it stops,
what it expected there, and whether that is a sure error, an unfinished statement or not for the grammar to say."""

from __future__ import annotations

from dataclasses import replace

from .ebnf import Unterminated, failure
from .errors import CLOSE, OPEN, mark, parse_case, to_bytes
from .lexer import lexer_for
from .specs import Specs, in_range
from .syntax import engine_keywords, fragment_tokens, lexical_for, reserved_words, server_sql, versioned_grammar

STATUSES = ("ok", "error", "incomplete", "unknown")
CODES = ("unexpected-token", "reserved-word", "unexpected-end", "unterminated")
NAME_BUILTINS = {"identifier", "unreserved_identifier", "plain_identifier", "word"}
_levels: dict = {}


def _level(specs: Specs, syn_id: str, engine: str, version: str) -> str:
    from .grammar_coverage import coverage

    key = (id(specs), syn_id, engine)
    if key not in _levels:
        _levels[key] = (specs, coverage(specs, syn_id, engine))  # keeps specs alive: id() stays unique
    return next((c["level"] for c in _levels[key][1] if in_range(version, c)), "unknown")


def diagnose(specs: Specs, syn_id: str, engine: str, version: str, sql: str) -> dict:
    """One statement against one grammar: {status} or {status, code, start, end, expected[, reason]}; offsets are string
    indices. status: ok; error (the server rejects the statement, whatever follows the range); incomplete (it ends too
    early); unknown (the grammar stops there but cannot be sure: `reason` loose or coverage)."""
    entry = specs.get("syntax", syn_id)["grammars"][engine]
    embedded = bool(entry.get("lexical"))
    lexical = specs.get("lexical", entry["lexical"]) if embedded else lexical_for(specs, engine)
    grammar = versioned_grammar(specs, syn_id, engine, version)
    # embedded languages have no reserved-word list: all their keywords stay keywords
    reserved = None if embedded else reserved_words(engine, version)
    every = None if embedded else engine_keywords(engine, version)

    def stops(tokens):
        return failure(grammar, entry["start"], tokens, reserved, every)

    terminators: list = []
    try:
        tokens = fragment_tokens(entry, sql, lexical, version, terminators)
    except Unterminated as exc:
        return {"status": "incomplete", "code": "unterminated", "start": min(exc.start, len(sql)),
                "end": min(exc.end, len(sql)), "expected": []}
    stop = stops(tokens)
    if stop is not None and stop.index == len(tokens) and terminators:
        tokens = [*tokens, *terminators]  # inside a routine's body the last ';' belongs to the statement
        stop = stops(tokens)
    if stop is None:
        return {"status": "ok"}
    out: dict = {"status": "error", "code": "unexpected-token"}
    if stop.index == len(tokens):
        end = tokens[-1].end if tokens else 0
        out |= {"status": "incomplete", "code": "unexpected-end", "start": end, "end": end}
    else:
        tok = tokens[stop.index]
        out |= {"start": tok.start, "end": tok.end}
        if tok.kind == "word" and not embedded and NAME_BUILTINS & set(stop.expected):
            # as a quoted name it would fit, and the statement would go on after it
            further = stops([*tokens[:stop.index], replace(tok, kind="qident"), *tokens[stop.index + 1:]])
            if further is None or further.index > stop.index + 1:
                out["code"] = "reserved-word"
        if stop.qualifier and stop.index == len(tokens) - 1 and not terminators:  # DROP TABLE order: '.' can still follow
            out["status"] = "incomplete"
        if not embedded:  # grammars spell variables and parameters out: the lexer's whole token
            for t in lexer_for(specs, engine, version).tokens(sql):
                if t.start <= tok.start < t.end and t.kind in ("variable", "parameter"):
                    out |= {"start": t.start, "end": t.end}
    out["expected"] = stop.expected
    if _level(specs, syn_id, engine, version) not in ("complete", "partial"):
        out |= {"status": "unknown", "reason": "coverage"}
    elif stop.loose:
        out |= {"status": "unknown", "reason": "loose"}
    if entry.get("severity"):
        out["severity"] = entry["severity"]
    return out


def diagnose_unit(specs: Specs, engine: str, version: str, sql: str, settings: dict | None = None) -> list[dict]:
    """Every statement of a unit (T-SQL: a batch) with the grammar of its class (README, "Statement classification"):
    [{start, end, class, diagnosis}]; a class without a grammar is {status: unknown, reason: no-grammar}."""
    from .statements import classify_unit

    parts = classify_unit(specs, engine, version, sql, settings or {})
    out = []
    for i, part in enumerate(parts):
        until = parts[i + 1]["start"] if i + 1 < len(parts) else len(sql)
        cls = (part["statement"] or {}).get("class")
        entry = (specs.docs["syntax"].get(cls) or {"grammars": {}})["grammars"].get(engine)
        if entry is None or not in_range(version, entry):
            got: dict = {"status": "unknown", "reason": "no-grammar"}
        else:
            got = diagnose(specs, cls, engine, version, sql[part["start"]:until])
            if "start" in got:
                got |= {"start": got["start"] + part["start"], "end": got["end"] + part["start"]}
        out.append({"start": part["start"], "end": part["end"], "class": cls, "diagnosis": got})
    return out


def public(got: dict, sql: str, base: str = "") -> dict:
    """The answer with UTF-8 byte offsets and the text of the range."""
    if "start" not in got:
        return got
    shift = to_bytes(base, len(base))
    return {**got, "start": shift + to_bytes(sql, got["start"]), "end": shift + to_bytes(sql, got["end"]),
            "found": sql[got["start"]:got["end"]] or None}


# --- the corpus (tests/diagnostics) ------------------------------------------

def check_case(specs: Specs, case: dict, engine: str, version: str) -> list[str]:
    sql, want = parse_case(case["sql"])
    got = diagnose(specs, case["syntax"], engine, version, sql)
    rng = (got["start"], got["end"]) if "start" in got else None
    problems = []
    if rng != want:
        problems.append(f"the range is {mark(sql, rng)!r}")
    for key in ("status", "code", "reason", "severity"):
        if got.get(key) != case.get(key):
            problems.append(f"{key} is {got.get(key)}, expected {case.get(key)}")
    if "expected" in case and got.get("expected") != case["expected"]:
        problems.append(f"expected tokens are {got.get('expected')}")
    if (missing := [t for t in case.get("expected_has", []) if t not in got.get("expected", [])]):
        problems.append(f"not among the expected tokens: {', '.join(missing)} ({got.get('expected')})")
    return [f"{case['sql']!r} on {engine} {version}: {p}" for p in problems]


def server_range(specs: Specs, case: dict, engine: str) -> tuple[int, int] | None:
    """Where the server must report the error: `server`, else the case's own range. SQL Server names the last token of
    a statement that ends too early."""
    if "server" in case:
        return parse_case(case["server"])[1]
    sql, want = parse_case(case["sql"])
    if engine == "sqlserver" and case.get("code") == "unexpected-end":
        toks = [t for t in lexer_for(specs, engine, "0").tokens(sql) if t.kind not in ("whitespace", "comment")]
        return (toks[-1].start, toks[-1].end) if toks else want
    return want


def sent_statement(specs: Specs, case: dict, engine: str, version: str) -> tuple[str, int | None]:
    """The statement for the server and where the case's text starts in it (None: quoted as a literal)."""
    sql = parse_case(case["sql"])[0]
    wrap = specs.get("syntax", case["syntax"])["grammars"][engine].get("wrap") or "{{sql}}"
    return (server_sql(specs, case["syntax"], engine, sql, version),
            None if "{{literal}}" in wrap else len(wrap.split("{{sql}}")[0]))


def prefix_problems(specs: Specs, syn_id: str, engine: str, version: str, sql: str, picks: int = 3) -> list[str]:
    """A valid statement cut off after a token is unfinished, never an error (`picks` places, spread by its text)."""
    import hashlib

    entry = specs.get("syntax", syn_id)["grammars"][engine]
    lexical = specs.get("lexical", entry["lexical"]) if entry.get("lexical") else lexical_for(specs, engine)
    try:
        ends = [t.end for t in fragment_tokens(entry, sql, lexical, version)[:-1]]
    except ValueError:
        return []
    out = []
    first = int(hashlib.sha256(sql.encode()).hexdigest(), 16)
    for i in sorted({(first + k * max(len(ends) // picks, 1)) % len(ends) for k in range(picks)} if ends else ()):
        cut = sql[:ends[i]]
        got = diagnose(specs, syn_id, engine, version, cut)
        if got["status"] == "error":
            out.append(f"{syn_id} on {engine} {version}: the start of a valid statement is an error at "
                       f"{mark(cut, (got['start'], got['end']))!r} (of {sql!r})")
    return out


__all__ = ["CLOSE", "OPEN", "check_case", "diagnose", "diagnose_unit", "prefix_problems", "public", "server_range"]
