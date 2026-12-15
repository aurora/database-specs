"""Reference lexer and statement splitter, driven only by a lexical spec (README, "Lexing and splitting").

Consumers (libdbspec) implement the same rules and compare their output with `dbspecs show tokens` / `split`.
Offsets here are character offsets into the input; `to_json` converts them to UTF-8 byte offsets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .specs import in_range, parse_version

# --- characters ---------------------------------------------------------------

# Unicode White_Space (what Rust's char::is_whitespace and most regex engines use; Python's str.isspace differs).
WHITESPACE = frozenset("\t\n\v\f\r \x85\xa0\u1680\u2028\u2029\u202f\u205f\u3000"
                       + "".join(chr(c) for c in range(0x2000, 0x200B)))


def is_space(ch: str) -> bool:
    return ch in WHITESPACE


# --- conditions ---------------------------------------------------------------


def condition_holds(when: dict | None, settings: dict[str, str]) -> bool:
    """README, "Lexing and splitting": a setting's value is a comma-separated list; the condition holds when one
    item equals `value`, ignoring case. An unset setting enables nothing and disables nothing."""
    if when is None:
        return True
    value = settings.get(when["setting"])
    if value is None:
        value = next((v for k, v in settings.items() if k.lower() == when["setting"].lower()), None)
    matched = value is not None and any(item.strip().lower() == str(when["value"]).lower()
                                        for item in str(value).split(","))
    return matched if when["effect"] == "enables" else not matched


def applies(entry: dict, version: tuple, settings: dict[str, str]) -> bool:
    """A versioned / conditional entry applies to this server and session."""
    return in_range(version, entry) and condition_holds(entry.get("when"), settings)


def active_escapes(quote: dict, settings: dict[str, str]) -> set[str]:
    out = set()
    for esc in quote.get("escape", []):
        if isinstance(esc, str):
            out.add(esc)
        elif condition_holds(esc.get("when"), settings):
            out.add(esc["kind"])
    return out


# --- tokens -------------------------------------------------------------------

@dataclass
class Token:
    kind: str  # whitespace comment executable-open executable-close string identifier word number parameter
    #            variable operator punctuation terminator delimiter-command client-command batch-separator
    start: int
    end: int
    sub: str | None = None  # string / identifier / number / parameter / variable / comment kind
    value: str | None = None  # strings and quoted identifiers: the content, escapes resolved
    unterminated: bool = False
    version: str | None = None  # executable-open: the version gate (x.y.z) if any
    terminator: str | None = None  # delimiter-command: the new terminator
    count: int | None = None  # batch-separator: the repeat count

    def to_json(self, sql: str) -> dict:
        out = {"kind": self.kind, "start": len(sql[:self.start].encode()), "end": len(sql[:self.end].encode()),
               "text": sql[self.start:self.end]}
        for key in ("sub", "version", "terminator", "count"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        if self.unterminated:
            out["unterminated"] = True
        return out


TRIVIA = {"whitespace", "comment", "executable-open", "executable-close"}


@dataclass
class Lexer:
    lexical: dict
    version: tuple = (0, 0, 0)
    settings: dict[str, str] = field(default_factory=dict)
    word_pattern: str | None = None  # a syntax entry's own word pattern (embedded languages)
    grammar: bool = False  # for grammar checks: no variables and no parameters (grammars spell them out)

    def __post_init__(self):
        lex, v, s = self.lexical, self.version, self.settings
        ok = lambda e: applies(e, v, s)  # noqa: E731
        word = self.word_pattern or lex["identifiers"].get("word_pattern")
        self.word_re = re.compile(word) if word else None
        self.idents = [q for q in lex["identifiers"]["quotes"] if ok(q)]
        self.strings = [q for q in lex["strings"] if ok(q)]
        self.comments = sorted((c for c in lex["comments"] if ok(c)), key=lambda c: -len(c["open"]))
        self.numbers = [re.compile(n["pattern"]) for n in lex.get("numbers", []) if ok(n)]
        self.number_kinds = [n["kind"] for n in lex.get("numbers", []) if ok(n)]
        self.variables = [] if self.grammar else [(re.compile(x["pattern"]), x["kind"]) for x in lex.get("variables", [])]
        self.parameters = [] if self.grammar else [(re.compile(p["pattern"]), p["kind"])
                                                   for p in lex.get("parameters", []) if ok(p)]
        self.operators = sorted(lex.get("operators", []), key=len, reverse=True)
        st = lex["statements"]
        self.default_terminator = st["terminator"]
        self.delimiter = st.get("client_delimiter_command")
        self.client_commands = [c for c in st.get("client_commands", []) if applies(c, self.version, self.settings)]
        self.batch = st.get("batch_separator")
        if self.batch:
            kw = re.escape(self.batch["keyword"])
            count = r"(?:[ \t]+([0-9]+))?" if self.batch.get("count") else "()"
            flags = re.I if self.batch.get("case_insensitive") else 0
            self.batch_re = re.compile(rf"[ \t]*{kw}{count}[ \t]*(?=\r?\n|$)", flags)

    # -- quotes --

    def _quote_order(self) -> list[tuple[str, dict]]:
        quotes = [("identifier", q) for q in self.idents] + [("string", q) for q in self.strings]
        prefixed = [x for x in quotes if "prefix" in x[1] or "prefix_pattern" in x[1]]
        tagged = [x for x in quotes if "tag" in x[1] and x not in prefixed]
        plain = [x for x in quotes if x not in prefixed and x not in tagged]
        return prefixed + tagged + sorted(plain, key=lambda x: -len(x[1]["open"]))

    def _read_quoted(self, sql: str, j: int, q: dict) -> tuple[int, str, bool]:
        """From just after the opening delimiter: (end, content, unterminated)."""
        close, esc, n = q["close"], active_escapes(q, self.settings), len(sql)
        buf = []
        while j < n:
            if "backslash" in esc and sql[j] == "\\" and j + 1 < n:
                buf.append(sql[j + 1])
                j += 2
                continue
            if sql.startswith(close, j):
                if "double" in esc and sql.startswith(close, j + len(close)):
                    buf.append(close)
                    j += 2 * len(close)
                    continue
                return j + len(close), "".join(buf), False
            buf.append(sql[j])
            j += 1
        return n, "".join(buf), True

    def _quote(self, sql: str, i: int) -> Token | None:
        for kind, q in self._quote_order():
            j = i
            if "prefix" in q:
                p = q["prefix"]
                text = sql[i:i + len(p)]
                if not (text.upper() == p.upper() if q.get("prefix_case_insensitive") else text == p):
                    continue
                j = i + len(p)
            elif "prefix_pattern" in q:
                m = re.compile(q["prefix_pattern"], re.I if q.get("prefix_case_insensitive") else 0).match(sql, i)
                if not m:
                    continue
                j = m.end()
            if not sql.startswith(q["open"], j):
                continue
            sub = q.get("kind", "string" if kind == "string" else "quoted")
            if "tag" in q:
                m = re.compile(q["tag"]).match(sql, j + len(q["open"]))
                after = m.end() if m else j + len(q["open"])
                if not sql.startswith(q["close"], after):
                    continue
                delim = sql[j:after + len(q["close"])]
                k = sql.find(delim, after + len(q["close"]))
                if k < 0:
                    return Token(kind, i, len(sql), sub, sql[after + len(q["close"]):], unterminated=True)
                return Token(kind, i, k + len(delim), sub, sql[after + len(q["close"]):k])
            end, value, unterminated = self._read_quoted(sql, j + len(q["open"]), q)
            while q.get("continuation") == "newline" and not unterminated:
                k = end
                while k < len(sql) and is_space(sql[k]):
                    k += 1
                if "\n" not in sql[end:k] or not sql.startswith(q["open"], k):
                    break
                end, more, unterminated = self._read_quoted(sql, k + len(q["open"]), q)
                value += more
            return Token(kind, i, end, sub, value, unterminated)
        return None

    # -- comments --

    def _comment(self, sql: str, i: int, in_executable: bool) -> Token | None:
        n = len(sql)
        for c in self.comments:
            if not sql.startswith(c["open"], i):
                continue
            j = i + len(c["open"])
            if c.get("requires_trailing_whitespace") and j < n and not (is_space(sql[j]) or ord(sql[j]) < 32):
                continue
            kind = c["kind"]
            if kind == "line":
                k = sql.find("\n", j)
                return Token("comment", i, n if k < 0 else k, "line")
            if kind == "executable":
                if in_executable:
                    continue
                version = None
                digits = c.get("version_digits")
                if digits:
                    m = re.compile(r"[0-9]+").match(sql, j)
                    run = m.group(0)[:digits["max"]] if m else ""
                    if len(run) >= digits["min"]:
                        version = (int(run[:-4]), int(run[-4:-2]), int(run[-2:]))
                        j += len(run)
                if version is None or self.version >= version:
                    vtext = ".".join(map(str, version)) if version else None
                    return Token("executable-open", i, j, "executable", version=vtext)
            close = c["close"]
            depth, k = 1, j
            while k < n:
                if c.get("nestable") and sql.startswith(c["open"], k):
                    depth, k = depth + 1, k + len(c["open"])
                elif sql.startswith(close, k):
                    depth, k = depth - 1, k + len(close)
                    if depth == 0:
                        return Token("comment", i, k, kind)
                else:
                    k += 1
            return Token("comment", i, n, kind, unterminated=True)
        return None

    # -- the token loop --

    def tokens(self, sql: str) -> list[Token]:
        out: list[Token] = []
        n, i = len(sql), 0
        terminator = self.default_terminator
        executable: Token | None = None  # the open executable comment
        executable_close = None
        statement_start = True
        batch_start = True  # batch dialects: no significant token since the last separator
        esc_outside = self.lexical.get("escape_outside_quotes") == "backslash"

        def separator_at(k: int) -> re.Match | None:
            """A batch separator line starting at k (k = 0 or just after a line break)."""
            return self.batch_re.match(sql, k) if self.batch and not executable else None

        def emit(tok: Token):
            nonlocal statement_start, batch_start
            out.append(tok)
            if tok.kind == "batch-separator":
                batch_start = True
            elif tok.kind not in TRIVIA and tok.kind != "client-command":
                batch_start = False
            if tok.kind in ("terminator", "delimiter-command", "batch-separator") \
                    or (tok.kind == "client-command" and tok.sub != "other"):
                statement_start = True
            elif tok.kind == "client-command":
                pass
            elif tok.kind not in TRIVIA:
                statement_start = False

        while i < n:
            ch = sql[i]
            # batch separator: at the start of the input, or a line break followed by the separator line
            if self.batch and (i == 0 or ch in "\r\n"):
                k = i
                if ch == "\r" and sql.startswith("\r\n", i):
                    k = i + 2
                elif ch == "\n":
                    k = i + 1
                m = separator_at(k)
                if m:
                    emit(Token("batch-separator", i, m.end(), count=int(m.group(1)) if m.group(1) else None))
                    i = m.end()
                    continue
            if executable and sql.startswith(executable_close, i):
                emit(Token("executable-close", i, i + len(executable_close), "executable"))
                executable = None
                i += len(executable_close)
                continue
            if is_space(ch):
                j = i + 1
                while j < n and is_space(sql[j]):
                    if self.batch and sql[j] in "\r\n":
                        k = j + (2 if sql.startswith("\r\n", j) else 1)
                        if separator_at(k):
                            break
                    j += 1
                emit(Token("whitespace", i, j))
                i = j
                continue
            if self.delimiter and statement_start and not executable:
                tok = self._delimiter_command(sql, i)
                if tok:
                    emit(tok)
                    terminator = tok.terminator
                    i = tok.end
                    continue
            if terminator and sql.startswith(terminator, i):
                emit(Token("terminator", i, i + len(terminator)))
                i += len(terminator)
                continue
            tok = self._comment(sql, i, executable is not None)
            if tok:
                emit(tok)
                if tok.kind == "executable-open":
                    executable = tok
                    executable_close = next(c["close"] for c in self.comments
                                            if c["kind"] == "executable" and sql.startswith(c["open"], i))
                i = tok.end
                continue
            tok = self._quote(sql, i)
            if tok:
                emit(tok)
                i = tok.end
                continue
            if self.client_commands and not executable:
                tok = self._client_command(sql, i, batch_start if self.batch else statement_start)
                if tok:
                    emit(tok)
                    i = tok.end
                    continue
            if esc_outside and ch == "\\" and i + 1 < n:
                emit(Token("punctuation", i, i + 1))
                emit(Token("punctuation", i + 1, i + 2))
                i += 2
                continue
            tok = self._candidate(sql, i)
            if not tok:
                op = next((o for o in self.operators if sql.startswith(o, i)), None)
                tok = Token("operator", i, i + len(op)) if op else None
            if tok:
                # the terminator ends a word, number or operator where it starts (DELIMITER $$: END$$)
                cut = sql.find(terminator, i + 1, tok.end) if terminator else -1
                if cut > 0:
                    tok = self._candidate(sql[:cut], i) or Token("operator" if tok.kind == "operator" else "punctuation", i, cut)
                emit(tok)
                i = tok.end
                continue
            emit(Token("punctuation", i, i + 1))
            i += 1
        if executable:
            executable.unterminated = True
        return out

    def _client_command(self, sql: str, i: int, statement_start: bool) -> Token | None:
        """A command of the vendor's command-line client at i (statements.client_commands)."""
        best = None
        for c in self.client_commands:
            if c["position"] == "statement-start" and not (statement_start and self._line_start(sql, i)):
                continue
            for form in c["forms"]:
                text = sql[i:i + len(form)]
                if not (text.upper() == form.upper() if c.get("case_insensitive") else text == form):
                    continue
                after = sql[i + len(form):i + len(form) + 1]
                if c.get("word") and after and not (is_space(after) or after == ";"):
                    continue
                if best is None or len(form) > len(best[1]):
                    best = (c, form)
        if not best:
            return None
        c, form = best
        end = i + len(form)
        if c["reach"] == "line":
            nl = sql.find("\n", end)
            end = len(sql) if nl < 0 else nl
            while end > i + len(form) and sql[end - 1] in "\r \t":
                end -= 1
        return Token("client-command", i, end, c["effect"])

    def _line_start(self, sql: str, i: int) -> bool:
        line = sql.rfind("\n", 0, i) + 1
        return all(is_space(c) for c in sql[line:i])

    def _delimiter_command(self, sql: str, i: int) -> Token | None:
        if not self._line_start(sql, i):
            return None
        kw = self.delimiter["keyword"]
        text = sql[i:i + len(kw)]
        if not (text.upper() == kw.upper() if self.delimiter.get("case_insensitive") else text == kw):
            return None
        j = i + len(kw)
        k = j
        while k < len(sql) and sql[k] in " \t":
            k += 1
        start = k
        while k < len(sql) and not is_space(sql[k]):
            k += 1
        if k == start or start == j:
            return None
        end = sql.find("\n", k)
        end = len(sql) if end < 0 else end
        while end > k and sql[end - 1] == "\r":
            end -= 1
        return Token("delimiter-command", i, end, terminator=sql[start:k])

    def _candidate(self, sql: str, i: int) -> Token | None:
        """Numbers, variables, parameters, words: the longest match; on a tie in this order."""
        best: Token | None = None
        candidates = [(r, "number", k) for r, k in zip(self.numbers, self.number_kinds)]
        candidates += [(r, "variable", k) for r, k in self.variables]
        candidates += [(r, "parameter", k) for r, k in self.parameters]
        if self.word_re:
            candidates.append((self.word_re, "word", None))
        for regex, kind, sub in candidates:
            m = regex.match(sql, i)
            if m and m.end() > i and (best is None or m.end() > best.end):
                best = Token(kind, i, m.end(), sub)
        return best


# --- splitting ------------------------------------------------------------------


@dataclass
class Unit:
    kind: str  # statement | batch | client-command
    start: int
    end: int
    repeat: int | None = None
    complete: bool = True  # false only for the last unit: the script ends inside a block or an unterminated token

    def to_json(self, sql: str) -> dict:
        out = {"kind": self.kind, "start": len(sql[:self.start].encode()), "end": len(sql[:self.end].encode()),
               "text": sql[self.start:self.end]}
        if self.repeat is not None:
            out["repeat"] = self.repeat
        if not self.complete:
            out["complete"] = False
        return out


@dataclass
class _Open:
    rule: dict
    statement_block: bool


def split(lexer: Lexer, sql: str) -> list[Unit]:
    """The units a client sends: statements, or batches where the dialect has a batch separator."""
    tokens = lexer.tokens(sql)
    st = lexer.lexical["statements"]
    batches = bool(st.get("batch_separator"))
    blocks = [] if batches else [b for b in st.get("blocks", []) if applies(b, lexer.version, lexer.settings)]
    start_after = {w.upper() for w in st.get("statement_start_after", [])}
    labels = st.get("labels", False)
    inner_terminator = st["terminator"]
    units: list[Unit] = []
    current: list[Token] = []
    stack: list[_Open] = []
    words: list[str] = []  # the first words of the current statement (for `within`)
    statement_start = True

    sig = [t for t in tokens if t.kind not in TRIVIA]
    word_at = {id(t): k for k, t in enumerate(sig)}

    def text(t: Token) -> str:
        return sql[t.start:t.end].upper()

    def seq_at(k: int, seq: list[str]) -> bool:
        if k + len(seq) > len(sig):
            return False
        return all(sig[k + x].kind == "word" and text(sig[k + x]) == w.upper() for x, w in enumerate(seq))

    def flush(repeat=None, final=False):
        nonlocal current, stack, words, statement_start
        body = [t for t in current if t.kind not in ("whitespace", "comment", "executable-open", "executable-close")]
        if body:
            kept = [t for t in current if t.kind != "whitespace"]
            complete = not (final and (stack or any(t.unterminated for t in current)))
            units.append(Unit("batch" if batches else "statement", kept[0].start, kept[-1].end, repeat, complete))
        current, stack, words, statement_start = [], [], [], True

    skip = 0  # significant tokens consumed by a matched sequence
    for t in tokens:
        if t.kind == "client-command":
            if t.sub == "discards-statement":
                current, stack, words, statement_start = [], [], [], True
            else:
                flush()
            units.append(Unit("client-command", t.start, t.end))
            continue
        if t.kind == "batch-separator":
            flush(t.count)
            continue
        if t.kind == "delimiter-command":
            flush()
            continue
        if t.kind == "terminator" and not batches and not stack:
            flush()
            continue
        current.append(t)
        if t.kind in TRIVIA or batches:
            continue
        if skip:
            skip -= 1
            continue
        k = word_at[id(t)]
        if t.kind == "word" and len(words) < 8:
            words.append(text(t))
        if t.kind == "terminator" or (t.kind == "punctuation" and sql[t.start:t.end] == inner_terminator):
            statement_start = bool(stack) and stack[-1].statement_block
            continue
        if t.kind != "word":
            statement_start = False
            continue
        if stack:
            ends = sorted(stack[-1].rule["end"], key=len, reverse=True)
            seq = next((e for e in ends if seq_at(k, e)), None)
            if seq:
                stack.pop()
                skip = len(seq) - 1
                statement_start = False
                continue
        opened = None
        for rule in blocks:
            if rule.get("at_statement_start") and not statement_start:
                continue
            if rule.get("nested_only") and not stack:
                continue
            within = rule.get("within")
            if within and not any(words[:len(w)] == [x.upper() for x in w] for w in within):
                continue
            for seq in rule["begin"]:
                if seq_at(k, seq) and (opened is None or len(seq) > len(opened[1])):
                    opened = (rule, seq)
        if opened:
            stack.append(_Open(opened[0], statement_start))
            skip = len(opened[1]) - 1
            statement_start = stack[-1].statement_block
            continue
        if labels and statement_start and k + 1 < len(sig) and sig[k + 1].kind == "punctuation" \
                and sql[sig[k + 1].start:sig[k + 1].end] == ":":
            skip = 1
            continue
        statement_start = bool(stack) and stack[-1].statement_block and text(t) in start_after
    flush(final=True)
    return units


def lexer_for(specs, engine: str, version: str, settings: dict[str, str] | None = None) -> Lexer:
    from .syntax import lexical_for

    return Lexer(lexical_for(specs, engine), parse_version(version), settings or {})
