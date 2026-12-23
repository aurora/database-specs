"""Token classes for highlighting (README, "Highlighting"): a fixed list of class names and the rule that maps a token
of the reference lexer onto one. Dialects add data (keyword lists, lexical entries), never classes."""

from __future__ import annotations

from dataclasses import dataclass

from .lexer import Lexer, Token, lexer_for
from .specs import in_range, parse_version

CLASSES = [
    "keyword.reserved", "keyword.nonreserved", "type", "function", "identifier", "identifier.quoted", "string",
    "number", "comment.line", "comment.block", "comment.hint", "comment.executable", "operator", "punctuation",
    "parameter", "variable", "client-command", "unterminated", "unknown",
]

# single characters the lexer emits as plain tokens: grouping and separators, operator characters; anything else unknown
PUNCTUATION = set("(),.;[]{}")
OPERATOR_CHARS = set("+-*/%=<>!~^&|#?@:")


@dataclass
class Classified:
    token: Token
    cls: str
    start: int  # the token's range without surrounding whitespace (a batch separator starts at the line break)
    end: int

    def to_json(self, sql: str) -> dict:
        return {"class": self.cls, "start": len(sql[:self.start].encode()), "end": len(sql[:self.end].encode()),
                "text": sql[self.start:self.end]}


_KEYWORD_SETS: dict[int, tuple[dict, frozenset[str], frozenset[str]]] = {}


def keyword_lists(engine: str, version: str) -> tuple[frozenset[str], frozenset[str]]:
    """(reserved, nonreserved) for the version (README, "Keyword lists"); empty where no list exists. An incomplete
    list (reserved words only) leaves nonreserved empty. Built once per keyword document (the entry keeps the
    document, so its id is not reused)."""
    from . import keywords as kw

    found = kw.resolve(engine, version)
    if found is None:
        return frozenset(), frozenset()
    doc = found[0]
    if id(doc) not in _KEYWORD_SETS:
        _KEYWORD_SETS[id(doc)] = (doc, frozenset(doc["reserved"]), frozenset(doc.get("nonreserved", [])))
    return _KEYWORD_SETS[id(doc)][1:]


def token_class(tok: Token, text: str, reserved: set[str], nonreserved: set[str]) -> str | None:
    """The class of one token; None for whitespace."""
    k = tok.kind
    if k == "whitespace":
        return None
    if tok.unterminated and k in ("string", "identifier", "comment"):
        return "unterminated"
    if k == "comment":
        return {"line": "comment.line", "hint": "comment.hint", "executable": "comment.executable"}.get(tok.sub,
                                                                                                       "comment.block")
    if k in ("executable-open", "executable-close"):
        return "comment.executable"
    if k == "string":
        return "string"
    if k == "identifier":
        return "identifier.quoted"
    if k == "number":
        return "number"
    if k == "parameter":
        return "parameter"
    if k == "variable":
        return "variable"
    if k in ("client-command", "delimiter-command", "batch-separator"):
        return "client-command"
    if k == "terminator":
        return "punctuation"
    if k == "word":
        w = text.upper()
        return "keyword.reserved" if w in reserved else "keyword.nonreserved" if w in nonreserved else "identifier"
    if k == "operator":
        return "operator"
    # punctuation: one character the lexer has no rule for
    if text in PUNCTUATION:
        return "punctuation"
    if text in OPERATOR_CHARS:
        return "operator"
    return "unknown"


def classify(lexer: Lexer, engine: str, version: str, sql: str, specs=None, fired: set | None = None) -> list[Classified]:
    """The class of every token; with specs, the dialect's context rules refine them (README, "Context rules")."""
    reserved, nonreserved = keyword_lists(engine, version)
    out = []
    for tok in lexer.tokens(sql):
        cls = token_class(tok, sql[tok.start:tok.end], reserved, nonreserved)
        if cls:
            start, end = tok.start, tok.end
            if tok.kind == "batch-separator":
                while start < end and sql[start].isspace():
                    start += 1
                while end > start and sql[end - 1].isspace():
                    end -= 1
            out.append(Classified(tok, cls, start, end))
    if specs is not None:
        from .context import apply

        used = apply(specs, engine, version, sql, out)
        if fired is not None:
            fired |= used
    return out


# --- the corpus (tests/highlight) -------------------------------------------------

def expected_tokens(case: dict, engine: str, version: str) -> list[list[str]]:
    """The expected [text, class] list of a case for one engine and version: an entry's by_version alternatives
    override its class, the last matching one wins."""
    out = []
    for t in case["tokens"]:
        if isinstance(t, list):
            out.append(t)
            continue
        cls = t["class"]
        for alt in t.get("by_version", []):
            if alt.get("engine", engine) == engine and in_range(version, alt):
                cls = alt["class"]
        out.append([t["text"], cls])
    return out


def case_settings(case: dict, engine: str) -> dict[str, str]:
    return dict(case.get("session", {}).get(engine, {}).get("settings", {}))


def check_case(specs, case: dict, engine: str, version: str, fired: set | None = None) -> tuple[list[str], list[Token]]:
    """Problems of the reference classification against the case; also returns the tokens (for coverage) and adds
    the context rules that changed a class to `fired`."""
    lexer = lexer_for(specs, engine, version, case_settings(case, engine))
    sql = case["script"]
    got_c = classify(lexer, engine, version, sql, specs, fired)
    got = [[sql[c.start:c.end], c.cls] for c in got_c]
    want = expected_tokens(case, engine, version)
    problems = []
    if got != want:
        diff = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
        problems.append(f"{engine} {version}: token {diff}: got {got[diff:diff + 3]!r}, expected {want[diff:diff + 3]!r}")
    return problems, [c.token for c in got_c]


def offline_versions(case: dict, engine: str) -> list[str]:
    """Versions a case is checked at offline: the versions with a keyword list (the test targets') in its range."""
    from . import keywords as kw

    rng = case.get("versions", {}).get(engine, {})
    return sorted((v for v in kw.stored_files().get(engine, {}) if in_range(v, rng)), key=parse_version)


def lexical_entries(lex: dict) -> list[tuple[str, object]]:
    """Every entry of a lexical spec a highlight corpus must cover: (label, entry)."""
    st = lex["statements"]
    out: list[tuple[str, object]] = []
    for q in lex["strings"]:
        out.append((f"string {q.get('prefix', '')}{q['open']} ({q.get('kind', 'string')})", q))
    for q in lex["identifiers"]["quotes"]:
        out.append((f"identifier quote {q.get('prefix', '')}{q['open']}", q))
    for c in lex["comments"]:
        out.append((f"{c['kind']} comment {c['open']}", c))
    variable_patterns = {v["pattern"] for v in lex.get("variables", [])}
    for key in ("numbers", "parameters", "variables"):
        for e in lex.get(key, []):
            if key == "parameters" and e["pattern"] in variable_patterns:
                continue  # never a token of its own: a variable with the same pattern wins (T-SQL @name)
            out.append((f"{key[:-1]} {e['kind']} /{e['pattern']}/", e))
    for op in lex.get("operators", []):
        out.append((f"operator {op}", op))
    for c in st.get("client_commands", []):
        out.append((f"client command {c['forms'][0]}", c))
    if st.get("client_delimiter_command"):
        out.append(("delimiter command", st["client_delimiter_command"]))
    if st.get("batch_separator"):
        out.append(("batch separator", st["batch_separator"]))
    return out


def coverage_problems(specs, dialect: str, engines: list[str]) -> list[str]:
    """Entries of the dialect's lexical spec that no token of its corpus comes from (on any version checked)."""
    from .syntax import lexical_for

    seen: set = set()
    for case in specs.docs["highlight"].values():
        for engine in case["engines"]:
            if engine not in engines:
                continue
            for version in offline_versions(case, engine):
                _, toks = check_case(specs, case, engine, version)
                seen |= {t.rule if isinstance(t.rule, str) else id(t.rule) for t in toks if t.rule is not None}
    lex = lexical_for(specs, engines[0])
    return [label for label, e in lexical_entries(lex) if (e if isinstance(e, str) else id(e)) not in seen]
