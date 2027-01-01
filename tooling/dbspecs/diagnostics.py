"""Syntax diagnostics (README, "Syntax diagnostics"): what the grammar of a statement says about it - where it stops,
what it expected there, and whether that is a sure error, an unfinished statement or not for the grammar to say."""

from __future__ import annotations

from dataclasses import replace

from .ebnf import END, Tok, Unterminated, expected_next, failure, in_order, tokenize
from .errors import CLOSE, OPEN, mark, parse_case, to_bytes
from .lexer import condition_holds, lexer_for
from .specs import Specs, in_range
from .statements import NAME, TERMINATOR
from .syntax import engine_keywords, fragment_tokens, lexical_for, reserved_words, server_sql, versioned_grammar

STATUSES = ("ok", "error", "incomplete", "unknown")
CODES = ("unexpected-token", "reserved-word", "unexpected-end", "unterminated")
NAME_BUILTINS = {"identifier", "unreserved_identifier", "plain_identifier", "word"}
_levels: dict = {}
_names: dict = {}


def _level(specs: Specs, syn_id: str, engine: str, version: str) -> str:
    from .grammar_coverage import coverage

    key = (id(specs), syn_id, engine)
    if key not in _levels:
        _levels[key] = (specs, coverage(specs, syn_id, engine))  # keeps specs alive: id() stays unique
    return next((c["level"] for c in _levels[key][1] if in_range(version, c)), "unknown")


def _grammar_describes(specs: Specs, engine: str, settings: dict | None) -> bool:
    """False in a session whose parser reads another grammar (`other_grammar` of the lexical spec: MariaDB ORACLE)."""
    return not any(condition_holds(when, settings or {}) for when in lexical_for(specs, engine).get("other_grammar", []))


def _answer(specs: Specs, syn_id: str, engine: str, version: str, tokens: list, terminators: list, lexed: list,
            unterminated: tuple[int, int] | None = None) -> tuple[dict, int]:
    """The answer for grammar tokens, and how many of them the grammar takes. `lexed`: the lexer's tokens (empty for an
    embedded language); `unterminated`: a quote or comment without its end after the tokens."""
    entry = specs.get("syntax", syn_id)["grammars"][engine]
    embedded = bool(entry.get("lexical"))
    grammar = versioned_grammar(specs, syn_id, engine, version)
    # embedded languages have no reserved-word list: all their keywords stay keywords
    reserved = None if embedded else reserved_words(engine, version)
    every = None if embedded else engine_keywords(engine, version)

    def stops(toks):
        return failure(grammar, entry["start"], toks, reserved, every)

    stop = stops(tokens)
    if unterminated and (stop is None or stop.index >= len(tokens) - 1):  # U&"x" UESCAPE '...: one token with it
        return {"status": "incomplete", "code": "unterminated", "start": unterminated[0], "end": unterminated[1],
                "expected": []}, len(tokens)
    if stop is not None and stop.index == len(tokens) and terminators:
        tokens = [*tokens, *terminators]  # inside a routine's body the last ';' belongs to the statement
        stop = stops(tokens)
    if stop is None:
        return {"status": "ok"}, len(tokens)
    out: dict = {"status": "error", "code": "unexpected-token"}
    if stop.index == len(tokens):
        end = tokens[-1].end if tokens else 0
        out |= {"status": "incomplete", "code": "unexpected-end", "start": end, "end": end}
    else:
        tok = tokens[stop.index]
        out |= {"start": tok.start, "end": tok.end}
        if tok.kind == "word" and not embedded and NAME_BUILTINS & {x.split(":")[0] for x in stop.expected}:
            # as a quoted name it would fit, and the statement would go on after it
            further = stops([*tokens[:stop.index], replace(tok, kind="qident"), *tokens[stop.index + 1:]])
            if further is None or further.index > stop.index + 1:
                out["code"] = "reserved-word"
        if stop.qualifier and stop.index == len(tokens) - 1 and not terminators and not unterminated:
            out["status"] = "incomplete"  # DROP TABLE order: '.' can still follow
        for t in lexed:  # grammars spell variables and parameters out: the lexer's whole token
            if t.start <= tok.start < t.end and t.kind in ("variable", "parameter"):
                out |= {"start": t.start, "end": t.end}
    out["expected"] = stop.expected
    if _level(specs, syn_id, engine, version) not in ("complete", "partial"):
        out |= {"status": "unknown", "reason": "coverage"}
    elif stop.loose:
        out |= {"status": "unknown", "reason": "loose"}
    if entry.get("severity"):
        out["severity"] = entry["severity"]
    return out, stop.index


def _other_session(got: dict) -> dict:
    return got if got["status"] == "ok" else {**got, "status": "unknown", "reason": "settings"}


def diagnose(specs: Specs, syn_id: str, engine: str, version: str, sql: str, settings: dict | None = None) -> dict:
    """One statement against one grammar: {status} or {status, code, start, end, expected[, reason]}; offsets are string
    indices. status: ok; error (the server rejects the statement, whatever follows the range); incomplete (it ends too
    early); unknown (the grammar stops there but cannot be sure: `reason` loose, coverage or settings)."""
    entry = specs.get("syntax", syn_id)["grammars"][engine]
    embedded = bool(entry.get("lexical"))
    lexical = specs.get("lexical", entry["lexical"]) if embedded else lexical_for(specs, engine)
    terminators: list = []
    unterminated = None
    try:
        tokens = fragment_tokens(entry, sql, lexical, version, terminators, settings)
    except Unterminated as exc:
        tokens, unterminated = exc.tokens, (min(exc.start, len(sql)), min(exc.end, len(sql)))
    lexed = [] if embedded else lexer_for(specs, engine, version, settings).tokens(sql)
    got = _answer(specs, syn_id, engine, version, tokens, terminators, lexed, unterminated)[0]
    return got if embedded or _grammar_describes(specs, engine, settings) else _other_session(got)


def _statement_grammars(specs: Specs, engine: str, version: str) -> tuple[str, ...]:
    """The specs whose grammar for the engine and version describes whole statements."""
    key = (id(specs), engine, version)
    if key not in _names:
        _names[key] = (specs, tuple(
            sid for sid, syn in sorted(specs.docs["syntax"].items()) if (e := syn["grammars"].get(engine))
            and in_range(version, e) and not e.get("wrap") and not e.get("lexical")))
    return _names[key][1]


def _by_class(specs: Specs, engine: str, version: str, cls: str | None, *args) -> tuple[dict, int]:
    """The answer of the class's grammar; where that is not `ok`, of the grammar that gets furthest. Without a class
    (no rule fits) only that a grammar takes the whole text counts."""
    names = _statement_grammars(specs, engine, version)
    got, at, expected = {"status": "unknown", "reason": "no-grammar"}, len(args[0]) - 1, set()
    if cls in names:
        got, at = _answer(specs, cls, engine, version, *args)
        if got["status"] not in ("error", "incomplete") or got.get("code") == "unterminated":
            return got, at
        expected = set(got["expected"])
    elif cls or not args[0]:
        return got, 0
    for name in names:
        if name == cls:
            continue
        other, index = _answer(specs, name, engine, version, *args)
        if other["status"] == "ok":
            return other, index
        if index > at or index == at and got["status"] == "error" and other["status"] == "incomplete":
            got, at, expected = other, index, set(other["expected"])
        elif index == at and got["status"] == other["status"] == "incomplete" and other["code"] == got["code"]:
            expected |= set(other["expected"])
    if "expected" in got:
        got = {**got, "expected": in_order(expected)}
    return got, at


def diagnose_unit(specs: Specs, engine: str, version: str, sql: str, settings: dict | None = None) -> list[dict]:
    """Every statement of a unit (T-SQL: a batch) with the grammar of its class (README, "Statement classification"):
    [{start, end, class, diagnosis}]; a class without a grammar is {status: unknown, reason: no-grammar}."""
    from .statements import _prepare, _statements, could_become, main_start, rules_for, starts_statement

    doc, toks, words = _prepare(specs, engine, version, sql, settings or {})
    if not doc:
        return []
    rules = rules_for(specs, engine, version)
    unterminated = None
    ends: list = []
    try:
        tokens = tokenize(sql, lexical_for(specs, engine), None, version, settings, ends)
    except Unterminated as exc:
        tokens, unterminated = exc.tokens, (min(exc.start, len(sql)), min(exc.end, len(sql)))
    tokens += ends
    described = _grammar_describes(specs, engine, settings)
    out = []
    i = 0
    while (found := next(_statements(doc, words, rules, i=i), None)) is not None:
        i, main, end, rule = found
        # SET STATEMENT ... FOR: the grammar is that of the statement after it
        first = main_start(words, {"set_statement": doc.get("prefix", {}).get("set_statement")}, i)
        until = next((toks[k].start for k in range(end, len(words)) if words[k] != TERMINATOR), len(sql) + 1)
        part = [t for t in tokens if first < len(toks) and toks[first].start <= t.start < until]
        last: list = []
        while part and part[-1] == Tok("punct", ";"):
            last.insert(0, part.pop())
        open_here = unterminated if unterminated and unterminated[0] < until else None
        cls = rule["class"] if rule else None
        got, _ = _by_class(specs, engine, version, cls, part, last, toks, open_here)
        stop = next((k for k in range(first + 1, end) if toks[k].start == got.get("start")), None)
        if doc.get("batch") and got["status"] == "error" and END in got["expected"] and stop \
                and starts_statement(words, stop, rules):
            got, end = {"status": "ok"}, stop  # T-SQL needs no ';' between statements
        elif got["status"] == "error" and until > len(sql) and not last and not open_here \
                and set(could_become(words, main, rules, toks[-1].end == len(sql))) - set(_statement_grammars(specs, engine, version)):
            got = {"status": "unknown", "reason": "no-grammar"}
        if not described:
            got = _other_session(got)
        out.append({"start": toks[i].start, "end": toks[end - 1].end, "class": cls, "diagnosis": got})
        if not doc.get("batch"):
            break
        i = end
    return out


def _first_words(rules: list[dict]) -> set[str]:
    """The words the classification's rules start with."""
    firsts = [seq[0] for r in rules for seq in r["match"] if seq[0] != NAME]
    return {w for el in firsts for w in (el if isinstance(el, list) else [el]) if w[0].isalpha()}


def expected_after(specs: Specs, engine: str, version: str, prefix: str) -> dict | None:
    """What the grammars expect after `prefix`, the text of a unit before the cursor (README, "Completion", "From the
    grammar"): {syntax: [spec ids], expected, loose}; None when no grammar takes the prefix."""
    from .statements import _prepare, _statements, could_become, main_start, rules_for, starts_statement

    try:
        last: list = []
        tokens = tokenize(prefix, lexical_for(specs, engine), None, version, None, last)
    except ValueError:
        return None
    names = _statement_grammars(specs, engine, version)
    reserved, every = reserved_words(engine, version), engine_keywords(engine, version)
    rules = rules_for(specs, engine, version)

    def ask(ids, toks, own=None) -> dict | None:
        found = {}
        for sid in ids:
            got = expected_next(versioned_grammar(specs, sid, engine, version),
                                specs.get("syntax", sid)["grammars"][engine]["start"], toks, reserved, every)
            if got:
                found[sid] = got
        if not found:
            return None
        # UPDATE: whether UPDATE STATISTICS is covered says nothing about the grammar of the statement's own class
        loose = any(way for _, way in found.values()) or any(
            _level(specs, sid, engine, version) not in ("complete", "partial") for sid in ([own] if own in found else found))
        return {"syntax": sorted(found), "expected": in_order({t for exp, _ in found.values() for t in exp}), "loose": loose}

    def with_words(got: dict, words) -> dict:
        return {**got, "expected": in_order({*got["expected"], *(f"'{w}'" for w in words)})}

    def starts() -> dict | None:
        got = ask(names, [])
        return with_words(got, _first_words(rules)) if got else None

    doc, toks, words = _prepare(specs, engine, version, prefix, {})
    tokens += last
    if not doc or not tokens:
        return starts()
    batch = doc.get("batch")
    found = None
    guessed = False
    i = 0
    while (one := next(_statements(doc, words, rules, i=i), None)) is not None:
        i, main, end, rule = one
        cls = rule["class"] if rule else None
        found = None
        if end < len(words) and any(w != TERMINATOR for w in words[end:]):
            i = end  # ended by a terminator: only the last statement counts
            continue
        first = main_start(words, {"set_statement": doc.get("prefix", {}).get("set_statement")}, i)
        part = [t for t in tokens if first < len(toks) and toks[first].start <= t.start]
        become = set(could_become(words, main, rules, False))
        if become - {cls}:
            found = ask([n for n in names if n in become or n == cls], part, cls)
        if found is None and batch:  # T-SQL needs no ';' between statements
            stop = None
            if cls in names:
                got = _answer(specs, cls, engine, version, part, [], toks)[0]
                if END in got.get("expected", ()):
                    stop = next((k for k in range(first + 1, end) if toks[k].start == got.get("start")), None)
                    if stop and not starts_statement(words, stop, rules):
                        stop = None
            else:
                # a statement without a grammar (DECLARE @x int) ends where a word outside parentheses can start the next
                depth = 0
                for k in range(main + 1, end):
                    depth += {"(": 1, ")": -1}.get(words[k], 0)
                    if depth == 0 and starts_statement(words, k, rules):
                        stop = k
                        break
                if stop and (found := ask(names, part)):
                    stop = None  # CREATE of a kind the classification does not name
                guessed = guessed or stop is not None
            if stop:
                i = stop
                continue
        if found is None:
            found = ask([cls] if cls in names else [], part, cls) or ask(names, part)
        if found and cls and cls not in names:
            found["loose"] = True
        if found is None and part and part[-1] == Tok("punct", ";"):
            found = starts()  # after a terminator: the next statement
        elif found and batch and END in found["expected"] and not (rule and rule["id"] in batch.get("rest_of_batch", [])):
            # the next statement without ';': its first word is reserved (else it would be an alias); WITH needs the ';'
            found = with_words(found, (_first_words(rules) & reserved) - {"WITH"})
        break
    return {**found, "loose": True} if found and guessed else found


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
    problems = []
    if "syntax" in case:
        got = diagnose(specs, case["syntax"], engine, version, sql, case.get("settings"))
    else:
        parts = diagnose_unit(specs, engine, version, sql, case.get("settings"))
        got = next((p["diagnosis"] for p in parts if p["diagnosis"]["status"] != "ok"), {"status": "ok"})
        if len(parts) != case.get("statements", 1):
            problems.append(f"{len(parts)} statements, expected {case.get('statements', 1)}")
    rng = (got["start"], got["end"]) if "start" in got else None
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
    if "server" in case:  # a marked text (the words none / runs / other-error have no place to compare)
        return parse_case(case["server"])[1]
    sql, want = parse_case(case["sql"])
    if engine == "sqlserver" and case.get("code") == "unexpected-end":
        toks = [t for t in lexer_for(specs, engine, "0").tokens(sql) if t.kind not in ("whitespace", "comment")]
        return (toks[-1].start, toks[-1].end) if toks else want
    return want


def sent_statement(specs: Specs, case: dict, engine: str, version: str) -> tuple[str, int | None]:
    """The statement for the server and where the case's text starts in it (None: quoted as a literal)."""
    sql = parse_case(case["sql"])[0]
    if "syntax" not in case:
        return sql, 0
    wrap = specs.get("syntax", case["syntax"])["grammars"][engine].get("wrap") or "{{sql}}"
    return (server_sql(specs, case["syntax"], engine, sql, version),
            None if "{{literal}}" in wrap else len(wrap.split("{{sql}}")[0]))


def prefix_problems(specs: Specs, syn_id: str, engine: str, version: str, sql: str, picks: int = 3) -> list[str]:
    """A valid statement is no error, and unfinished when it is cut off (`picks` places after a token and one inside a
    token, spread by its text). Whole statements are checked as a client does it (`diagnose_unit`): the class may change
    while they are typed. Cut inside a token, an error must be in the word being typed."""
    import hashlib

    entry = specs.get("syntax", syn_id)["grammars"][engine]
    lexical = specs.get("lexical", entry["lexical"]) if entry.get("lexical") else lexical_for(specs, engine)
    try:
        tokens = fragment_tokens(entry, sql, lexical, version)
    except ValueError:
        return []
    first = int(hashlib.sha256(sql.encode()).hexdigest(), 16)
    ends = [t.end for t in tokens[:-1]]
    cuts = {ends[(first + k * max(len(ends) // picks, 1)) % len(ends)] for k in range(picks)} if ends else set()
    whole = not entry.get("wrap") and not entry.get("lexical")
    if whole:
        cuts.add(len(sql))
        t = tokens[first % len(tokens)] if tokens else None
        if t and t.end - t.start > 1:
            cuts.add(t.start + 1 + first % (t.end - t.start - 1))
    out = []
    for at in sorted(cuts):
        cut = sql[:at]
        answers = ([p["diagnosis"] for p in diagnose_unit(specs, engine, version, cut)] if whole
                   else [diagnose(specs, syn_id, engine, version, cut)])
        for got in answers:
            typed = at not in ends and at < len(sql) and "start" in got and not any(c.isspace() for c in cut[got["start"]:])
            if got["status"] == "error" and not typed:
                out.append(f"{syn_id} on {engine} {version}: a valid statement or its start is an error at "
                           f"{mark(cut, (got['start'], got['end']))!r} (of {sql!r})")
    return out


__all__ = ["CLOSE", "OPEN", "check_case", "diagnose", "diagnose_unit", "prefix_problems", "public", "server_range"]
