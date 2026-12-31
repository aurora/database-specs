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


def _same_ascii(a: str, b: str) -> bool:
    """Equal ignoring the case of A-Z only (str.upper also maps other characters to ASCII letters)."""
    return a.isascii() and a.upper() == b.upper()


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
    name_end: int | None = None  # quoted identifiers with an escape clause: just after the closing quote
    unterminated: bool = False
    version: str | None = None  # executable-open: the version gate (x.y.z) if any
    terminator: str | None = None  # delimiter-command: the new terminator
    count: int | None = None  # batch-separator: the repeat count
    rule: object = field(default=None, repr=False, compare=False)  # the lexical entry (or operator) it came from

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
    grammar: bool = False  # for grammar checks: no variables (grammars spell them out)

    def __post_init__(self):
        lex, v, s = self.lexical, self.version, self.settings
        ok = lambda e: applies(e, v, s)  # noqa: E731
        older = next((p["pattern"] for p in lex["identifiers"].get("older_word_patterns", []) if v != (0, 0, 0) and ok(p)), None)
        word = self.word_pattern or older or lex["identifiers"].get("word_pattern")
        self.word_re = re.compile(word) if word else None
        extra = lex.get("extra_whitespace")
        self.extra_space = re.compile(extra) if extra else None
        self.space = re.compile(lex["whitespace"]) if "whitespace" in lex else None
        self.line_breaks = lex.get("line_breaks", "\n")
        self.idents = [q for q in lex["identifiers"]["quotes"] if ok(q)]
        self.strings = [q for q in lex["strings"] if ok(q)]
        self.comments = sorted((c for c in lex["comments"] if ok(c)), key=lambda c: -len(c["open"]))
        self.numbers = [(re.compile(n["pattern"]), n["kind"], n) for n in lex.get("numbers", []) if ok(n)]
        self.number_stop = lex.get("number_stop")
        self.variables = [] if self.grammar else [(re.compile(x["pattern"]), x["kind"], x) for x in lex.get("variables", [])
                                                 if ok(x)]
        self.parameters = [(re.compile(p["pattern"]), p["kind"], p) for p in lex.get("parameters", []) if ok(p)]
        self.operators = sorted(lex.get("operators", []), key=len, reverse=True)
        self.generic = lex.get("generic_operators")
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

    def is_space(self, ch: str) -> bool:
        if self.space:
            return bool(self.space.match(ch))
        return ch in WHITESPACE or bool(self.extra_space and self.extra_space.match(ch))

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

    def _escape_clause(self, sql: str, i: int, clause: dict) -> int | None:
        """The end of `UESCAPE '!'` after a quoted identifier that ends at i; None if it is not (completely) there.
        A backslash escape in the string (E'\\x21') is not decoded: such a string is accepted unchecked."""
        def skip(k: int) -> int:
            while k < len(sql):
                comment = self._comment(sql, k, False)
                if self.is_space(sql[k]):
                    k += 1
                elif comment:
                    k = comment.end
                else:
                    break
            return k

        k = skip(i)
        word = self._word(sql, k)
        if not word or not _same_ascii(sql[k:word.end], clause["keyword"]):
            return None
        k = skip(word.end)
        tok = self._quote(sql, k, strings_only=True)
        if not tok or tok.sub not in clause["string_kinds"] or tok.unterminated:
            return None
        escaped = "backslash" in active_escapes(tok.rule, self.settings) and "\\" in sql[tok.start:tok.end]
        return tok.end if escaped or re.fullmatch(clause["character"], tok.value or "") else None

    def _continues_at(self, sql: str, end: int, q: dict) -> int | None:
        """Where the next literal that continues the one ending at `end` opens, or None."""
        k, broken = end, False
        while k < len(sql):
            if self.is_space(sql[k]):
                broken = broken or sql[k] in self.line_breaks
                k += 1
                continue
            comment = self._comment(sql, k, False) if q.get("continuation_comments") else None
            if not comment or comment.sub != "line":
                break
            k = comment.end
        return k if broken and sql.startswith(q["open"], k) else None

    def _quote(self, sql: str, i: int, strings_only: bool = False) -> Token | None:
        for kind, q in self._quote_order():
            if strings_only and kind != "string":
                continue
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
                    return Token(kind, i, len(sql), sub, sql[after + len(q["close"]):], unterminated=True, rule=q)
                return Token(kind, i, k + len(delim), sub, sql[after + len(q["close"]):k], rule=q)
            end, value, unterminated = self._read_quoted(sql, j + len(q["open"]), q)
            while q.get("continuation") == "newline" and not unterminated:
                k = self._continues_at(sql, end, q)
                if k is None:
                    break
                end, more, unterminated = self._read_quoted(sql, k + len(q["open"]), q)
                value += more
            name_end = None
            if "escape_clause" in q and not unterminated:
                name_end = end
                end = self._escape_clause(sql, end, q["escape_clause"]) or end
            return Token(kind, i, end, sub, value, unterminated=unterminated, name_end=name_end, rule=q)
        return None

    # -- comments --

    def _comment(self, sql: str, i: int, in_executable: bool) -> Token | None:
        n = len(sql)
        for c in self.comments:
            if not sql.startswith(c["open"], i):
                continue
            j = i + len(c["open"])
            if c.get("requires_trailing_whitespace") and j < n and not (self.is_space(sql[j]) or ord(sql[j]) < 32):
                continue
            kind = c["kind"]
            if kind == "line":
                k = j
                while k < n and sql[k] not in self.line_breaks:
                    k += 1
                return Token("comment", i, k, "line", rule=c)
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
                excluded = c.get("version_excluded")
                skipped = bool(version and excluded
                               and parse_version(excluded["since"]) <= version < parse_version(excluded["until"]))
                if version is None or (self.version >= version and not skipped):
                    vtext = ".".join(map(str, version)) if version else None
                    return Token("executable-open", i, j, "executable", version=vtext, rule=c)
            close = c["close"]
            depth, k = 1, j
            while k < n:
                if c.get("nestable") and sql.startswith(c["open"], k):
                    depth, k = depth + 1, k + len(c["open"])
                elif sql.startswith(close, k):
                    depth, k = depth - 1, k + len(close)
                    if depth == 0:
                        return Token("comment", i, k, kind, rule=c)
                else:
                    k += 1
            return Token("comment", i, n, kind, unterminated=True, rule=c)
        return None

    # -- the token loop --

    def tokens(self, sql: str, terminator: str | None = None) -> list[Token]:
        """terminator: the one in effect at the start (a client that re-lexes the rest of a script after a setting
        change continues with the terminator a delimiter command set before)."""
        out: list[Token] = []
        n, i = len(sql), 0
        terminator = terminator or self.default_terminator
        executable: Token | None = None  # the open executable comment
        executable_close = None
        statement_start = True
        batch_start = True  # batch dialects: no significant token since the last separator
        esc_outside = self.lexical.get("escape_outside_quotes") == "backslash"
        name_dot = self.lexical["identifiers"].get("digit_names_after") if self.word_re else None
        name_at = -1  # where digit_names_after makes a name start, also where a number matches (t.1b, t.1)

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
                    emit(Token("batch-separator", i, m.end(), count=int(m.group(1)) if m.group(1) else None,
                               rule=self.batch))
                    i = m.end()
                    continue
            if executable and sql.startswith(executable_close, i):
                emit(Token("executable-close", i, i + len(executable_close), "executable"))
                executable = None
                i += len(executable_close)
                continue
            if self.is_space(ch):
                j = i + 1
                while j < n and self.is_space(sql[j]):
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
            if name_dot and sql.startswith(name_dot, i) and out and out[-1].kind == "word" and out[-1].end == i \
                    and self.word_re.match(sql, i + len(name_dot)):
                emit(Token("punctuation", i, i + len(name_dot)))
                i += len(name_dot)
                name_at = i
                continue
            candidate = self._word if i == name_at else self._candidate
            tok = candidate(sql, i)
            if not tok:
                op = next((o for o in self.operators if sql.startswith(o, i)), None)
                run = self._generic_operator(sql, i)
                if run and (not op or run > len(op)):
                    tok = Token("operator", i, i + run, rule=self.generic)
                else:
                    tok = Token("operator", i, i + len(op), rule=op) if op else None
            if tok:
                # the terminator ends a word, number or operator where it starts (DELIMITER $$: END$$)
                cut = sql.find(terminator, i + 1, tok.end) if terminator else -1
                if cut > 0:
                    tok = candidate(sql[:cut], i) or Token("operator" if tok.kind == "operator" else "punctuation", i, cut)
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
                if c.get("word") and after and not (self.is_space(after) or after == ";"):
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
        return Token("client-command", i, end, c["effect"], rule=c)

    def _line_start(self, sql: str, i: int) -> bool:
        line = sql.rfind("\n", 0, i) + 1
        return all(self.is_space(c) for c in sql[line:i])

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
        while k < len(sql) and not self.is_space(sql[k]):
            k += 1
        if k == start or start == j:
            return None
        end = sql.find("\n", k)
        end = len(sql) if end < 0 else end
        while end > k and sql[end - 1] == "\r":
            end -= 1
        return Token("delimiter-command", i, end, terminator=sql[start:k], rule=self.delimiter)

    def _generic_operator(self, sql: str, i: int) -> int:
        """Length of the operator the dialect's operator rule reads at i (lexical generic_operators), else 0: the
        longest run of its characters, cut where a comment starts, without trailing strip_trailing characters
        unless the run contains one of keep_trailing_with."""
        g = self.generic
        if not g or sql[i] not in g["chars"]:
            return 0
        j = i + 1
        while j < len(sql) and sql[j] in g["chars"] and not any(sql.startswith(c["open"], j) for c in self.comments):
            j += 1
        strip, keep = g.get("strip_trailing", ""), g.get("keep_trailing_with", "")
        if not any(c in keep for c in sql[i:j]):
            while j - i > 1 and sql[j - 1] in strip:
                j -= 1
        return j - i

    def _word(self, sql: str, i: int) -> Token | None:
        m = self.word_re.match(sql, i)
        return Token("word", i, m.end()) if m and m.end() > i else None

    def _candidate(self, sql: str, i: int) -> Token | None:
        """Numbers, variables, parameters, words: the longest match; on a tie in this order."""
        best: Token | None = None
        candidates = [(r, "number", k, e) for r, k, e in self.numbers]
        candidates += [(r, "variable", k, e) for r, k, e in self.variables]
        candidates += [(r, "parameter", k, e) for r, k, e in self.parameters]
        if self.word_re:
            candidates.append((self.word_re, "word", None, None))
        for regex, kind, sub, entry in candidates:
            m = regex.match(sql, i)
            if not m:
                continue
            end = m.end()
            if kind == "number" and self.number_stop:  # 1..10: the point belongs to the stop text, not to the number
                stop = sql.find(self.number_stop, i, end - 1 + len(self.number_stop))
                end = end if stop < 0 else stop
            if end > i and (best is None or end > best.end):
                best = Token(kind, i, end, sub, rule=entry)
        return best


# --- splitting ------------------------------------------------------------------


@dataclass
class Unit:
    kind: str  # statement | batch | client-command
    start: int
    end: int
    repeat: int | None = None
    complete: bool = True  # false only for the last unit: the script ends inside a block or an unterminated token
    changes_setting: list | None = None  # settings this unit changes for the session (setting_changes)

    def to_json(self, sql: str) -> dict:
        out = {"kind": self.kind, "start": len(sql[:self.start].encode()), "end": len(sql[:self.end].encode()),
               "text": sql[self.start:self.end]}
        if self.repeat is not None:
            out["repeat"] = self.repeat
        if not self.complete:
            out["complete"] = False
        if self.changes_setting:
            out["changes_setting"] = self.changes_setting
        return out


@dataclass
class _Open:
    rule: dict
    statement_block: bool


def split(lexer: Lexer, sql: str, terminator: str | None = None, whole_executable_comments: bool = False) -> list[Unit]:
    """The units a client sends: statements, or batches where the dialect has a batch separator. With
    whole_executable_comments, no terminator inside an open executable comment ends a unit (README, "Splitting"); the
    default cuts there, as the vendor clients do."""
    tokens = lexer.tokens(sql, terminator)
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
    in_executable = False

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
            changes = setting_changes(lexer, sql, current) or None
            units.append(Unit("batch" if batches else "statement", kept[0].start, kept[-1].end, repeat, complete,
                              changes))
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
        if t.kind in ("executable-open", "executable-close"):
            in_executable = whole_executable_comments and t.kind == "executable-open"
        if t.kind == "terminator" and not batches and not stack and not in_executable:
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


def setting_changes(lexer: Lexer, sql: str, tokens: list[Token]) -> list[str]:
    """The settings of lexical.setting_changes that this unit's tokens change for the session (README)."""
    sig = [t for t in tokens if t.kind not in TRIVIA]
    texts = [sql[t.start:t.end] for t in sig]
    up = [x.upper() for x in texts]
    out = []
    for entry in lexer.lexical.get("setting_changes", []):
        for form in entry["forms"]:
            if in_range(lexer.version, form) and _form_matches(form, sig, texts, up):
                out.append(entry["setting"])
                break
    return out


def _starts(up: list[str], seq: list[str], at: int = 0) -> bool:
    return up[at:at + len(seq)] == [w.upper() for w in seq]


def _form_matches(form: dict, sig: list, texts: list[str], up: list[str]) -> bool:
    kind = form["kind"]
    names = {n.upper() for n in form.get("names", [])}
    stmt = form.get("statement", [])
    assign = {a.upper() for a in form.get("assign", [])}
    if kind == "statement":
        return _starts(up, stmt)
    if kind == "reset":
        return _starts(up, stmt) and len(up) == len(stmt) + 1 and up[-1] in names
    if kind == "set":
        if not _starts(up, stmt):
            return False
        k = len(stmt)
        if k < len(up) and up[k] in {s.upper() for s in form.get("scopes", [])}:
            k += 1
        return k + 1 < len(up) and up[k] in names and up[k + 1] in assign
    if kind == "call":
        fn, arg = form["function"].upper(), form["argument"]
        for k in range(len(up) - 2):
            if up[k] == fn and texts[k + 1] == "(":
                depth, n, j = 0, 1, k + 2
                while j < len(up):
                    if texts[j] == "(":
                        depth += 1
                    elif texts[j] == ")":
                        if depth == 0:
                            break
                        depth -= 1
                    elif texts[j] == "," and depth == 0:
                        n += 1
                    elif n == arg and depth == 0 and sig[j].kind == "string" \
                            and (sig[j].value or "").upper() in names:
                        return True
                    j += 1
        return False
    if kind == "option-list":
        for k in range(len(up)):
            if _starts(up, stmt, k):
                j = k + len(stmt)
                while j < len(up):
                    if up[j] in names:
                        return True
                    if j + 1 < len(up) and texts[j + 1] == ",":
                        j += 2
                        continue
                    break
        return False
    if kind == "assignment-list":
        if not _starts(up, stmt):
            return False
        session_scopes = {s.upper() for s in form.get("session_scopes", [])}
        global_scopes = {s.upper() for s in form.get("global_scopes", [])}
        prefix = form.get("variable_prefix", "").upper()
        carried = "session"
        k, depth, at_target = len(stmt), 0, True
        while k < len(up):
            x = up[k]
            if texts[k] == "(":
                depth += 1
            elif texts[k] == ")":
                depth -= 1
            elif texts[k] == "," and depth == 0:
                at_target = True
                k += 1
                continue
            if at_target and depth == 0:
                at_target = False
                if x in session_scopes or x in global_scopes:
                    carried = "session" if x in session_scopes else "global"
                    k += 1
                    x = up[k] if k < len(up) else ""
                scope, name, nxt = carried, x, k + 1
                if prefix and x.startswith(prefix):
                    rest = x[len(prefix):]
                    word, dot, after = rest.partition(".")
                    if dot and word in session_scopes | global_scopes:  # one token: @@session.name
                        scope = "session" if word in session_scopes else "global"
                        name = after
                    elif rest in session_scopes | global_scopes and k + 2 < len(up) and texts[k + 1] == ".":
                        scope = "session" if rest in session_scopes else "global"
                        name, nxt = up[k + 2], k + 3
                    else:
                        scope, name = "session", rest
                if scope == "session" and name in names and nxt < len(up) and up[nxt] in assign:
                    return True
            k += 1
        return False
    raise ValueError(f"unknown setting change kind {kind}")


def lexer_for(specs, engine: str, version: str, settings: dict[str, str] | None = None) -> Lexer:
    from .syntax import lexical_for

    return Lexer(lexical_for(specs, engine), parse_version(version), settings or {})
