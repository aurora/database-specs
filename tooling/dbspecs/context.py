"""Context rules for highlighting (README, "Highlighting", "Context rules"): context/<dialect>.yaml refines the classes
the lexer alone gives (keyword.*, identifier) where the position decides: a name after FROM or AS, a word next to a
qualifier dot, a function call, a data type at a type position. Generic code over the tokens of each statement;
the dialect only adds data. Approximations by design: where no rule applies, the lexical class stays."""

from __future__ import annotations

from .specs import Specs

NAME_CLASSES = {"keyword.nonreserved", "identifier"}  # what a rule may turn into identifier / function / type
BOUNDARY_KINDS = {"terminator", "batch-separator", "delimiter-command", "client-command"}


def rules_for(specs: Specs, engine: str) -> dict | None:
    lexical = specs.get("engine", engine)["lexical"]
    return specs.docs["context"].get(lexical)


def _type_spellings(specs: Specs, engine: str, version: str) -> dict[str, list[tuple[str, ...]]]:
    """The version's type spellings (README, "Data types"; the list resolved like the keyword lists) as word tuples,
    longest first: those valid as column types and those valid in CAST."""
    from .types import resolve_list

    doc = resolve_list(specs, engine, version) if engine in specs.docs["types"] else None
    out: dict[str, list[tuple[str, ...]]] = {"column": [], "cast": []}
    for usage in out:
        found = {tuple(t["name"].upper().split()) for t in (doc or {}).get("types", [])
                 if t.get(usage, usage == "cast" and t["column"])}  # engines without CAST: column types
        out[usage] = sorted(found, key=len, reverse=True)
    return out


_GRAMMAR_WORDS: dict[tuple[int, str], set[str]] = {}


def _grammar_words(specs: Specs, engine: str) -> set[str]:
    """Keywords of the engine's grammars (where the keyword list has reserved words only, a keyword such as Sphinx
    WHERE is classed identifier: it must not count as an operand)."""
    key = (id(specs), engine)
    if key not in _GRAMMAR_WORDS:
        from .ebnf import GrammarError
        from .syntax import own_grammar

        words: set[str] = set()
        for syn_id, syn in specs.docs["syntax"].items():
            if engine in syn["grammars"]:
                try:  # every grammar file is read on its own, so imports add nothing; broken ones validate reports
                    words |= {w.upper() for w in own_grammar(specs, syn_id, engine).keywords()}
                except (GrammarError, FileNotFoundError):
                    pass
        _GRAMMAR_WORDS[key] = words
    return _GRAMMAR_WORDS[key]


_FUNCTION_NAMES: dict[tuple[int, str, str], tuple[Specs, frozenset[str]]] = {}


def _function_names(specs: Specs, engine: str, version: str) -> frozenset[str]:
    """Upper-case names of the version's documented functions (README, "Functions"); computed once per specs,
    engine and version (the entry keeps the specs object, so its id is not reused)."""
    key = (id(specs), engine, str(version))
    if key not in _FUNCTION_NAMES:
        from .functions import constructs_for, resolve_list

        doc = resolve_list(specs, engine, version) if specs.docs.get("functionlist") else None
        names = {f["name"].upper() for f in (doc or {}).get("functions", []) if not f.get("internal")}
        names |= {c["name"].upper() for c in constructs_for(specs, engine, version)}
        _FUNCTION_NAMES[key] = (specs, frozenset(names))
    return _FUNCTION_NAMES[key][1]


class _Statement:
    """The significant items (no comments) of one statement, with matching helpers."""

    def __init__(self, items, idx, sql, dot="."):
        self.items, self.idx, self.sql, self.dot = items, idx, sql, dot

    def __len__(self):
        return len(self.idx)

    def item(self, p):
        return self.items[self.idx[p]]

    def text(self, p):
        it = self.item(p)
        return self.sql[it.start:it.end]

    def kind(self, p):
        return self.item(p).token.kind

    def word(self, p):
        return p < len(self) and self.kind(p) == "word"

    def up(self, p):
        return self.text(p).upper() if self.word(p) else None

    def is_name(self, p):
        return p < len(self) and self.kind(p) in ("word", "identifier")

    def name_end(self, p):
        """End of a (qualified) name starting at p, or None."""
        if not self.is_name(p):
            return None
        q = p + 1
        while q + 1 < len(self) and self.text(q) == self.dot and self.is_name(q + 1):
            q += 2
        return q

    def match(self, p, seq, names: list | None = None):
        """End position if the sequence matches at p: words (ignoring case), literal tokens, $name, $variable.
        The start of every $name goes to `names`."""
        for el in seq:
            if p >= len(self):
                return None
            if el == "$name":
                if names is not None:
                    names.append(p)
                p = self.name_end(p)
                if p is None:
                    return None
                continue
            if el == "$variable":
                if self.kind(p) != "variable":
                    return None
                p += 1
                continue
            if self.word(p):
                if self.up(p) != el.upper():
                    return None
            elif self.text(p) != el:
                return None
            p += 1
        return p

    def skip(self, p, seqs):
        for seq in seqs or []:
            q = self.match(p, seq)
            if q is not None:
                return q
        return p


def _names_entry(entry) -> tuple[list, set[str], bool]:
    """(sequence, words that must not precede it, whether a call may follow the name) of a names_after entry."""
    if isinstance(entry, list):
        return entry, set(), False
    return entry["after"], {w.upper() for w in entry.get("unless_after", [])}, bool(entry.get("calls"))


def apply(specs: Specs, engine: str, version: str, sql: str, items: list) -> set[str]:
    """Refine the classes of `items` (Classified, whitespace left out) in place; returns the labels of the rules that
    changed a class, or kept a name from becoming a function (for the corpus coverage check)."""
    rules = rules_for(specs, engine)
    if not rules:
        return set()
    hl = rules.get("highlight", {})
    types = _type_spellings(specs, engine, version)
    not_columns = {w.upper() for w in hl.get("not_columns", [])}
    not_names = {w.upper() for w in hl.get("not_names", [])}
    paren = hl.get("call")
    fired: set[str] = set()
    function_names = _function_names(specs, engine, version)
    from . import keywords as kw

    kw_doc = kw.resolve(engine, version)
    # an incomplete keyword list (reserved words only) classes keywords as identifier: tell them apart by the grammars
    grammar_words = _grammar_words(specs, engine) if kw_doc and not kw_doc[0]["complete"] else set()

    # statements: split at terminators, batch separators and client commands
    stmts, cur = [], []
    for i, it in enumerate(items):
        if it.token.kind in BOUNDARY_KINDS:
            stmts.append(cur)
            cur = []
        elif not it.cls.startswith("comment."):
            cur.append(i)
    stmts.append(cur)

    for idx in stmts:
        st = _Statement(items, idx, sql, hl.get("qualifier", "."))
        fixed: set[int] = set()  # positions decided by a rule

        def call_follows(p):
            return (paren and p + 1 < len(st) and st.text(p + 1) == paren
                    and st.item(p + 1).start == st.item(p).end)

        def set_class(p, cls, label, reserved_too=False):
            it = st.item(p)
            if p in fixed:
                return
            fixed.add(p)
            if (it.cls in NAME_CLASSES or (reserved_too and it.cls == "keyword.reserved")) and it.cls != cls:
                it.cls = cls
                fired.add(label)
            elif it.cls in NAME_CLASSES and it.token.kind == "word" and call_follows(p):
                fired.add(label)  # kept a name from becoming a function (INSERT INTO t(a))

        def mark_name(p, label, calls=False):
            """Mark the (qualified) name at p; with calls, its last word stays for the call rule when ( follows."""
            if st.up(p) in not_names:
                return p
            q = st.name_end(p)
            if q is None:
                return p
            for r in range(p, q):
                if st.is_name(r) and not (calls and r == q - 1 and call_follows(r)):
                    set_class(r, "identifier", label)
            return q

        def mark_type(p, label, usage="column"):
            """The longest type spelling at p (word tokens; a parenthesised group may follow any word of it, as in
            time(3) with time zone) becomes type, also a reserved word; True if one matched."""
            for spelling in types[usage]:
                pos, q = [], p
                for k, w in enumerate(spelling):
                    if k and q < len(st) and st.text(q) == "(":  # parameters inside a multi-word name
                        depth = 0
                        while q < len(st):
                            depth += {"(": 1, ")": -1}.get(st.text(q), 0)
                            q += 1
                            if depth == 0:
                                break
                    if st.up(q) != w:
                        break
                    pos.append(q)
                    q += 1
                else:
                    for r in pos:
                        set_class(r, "type", label, reserved_too=True)
                    return True
            return False

        def after_prefix(prefixes, p):
            """No condition, or one of the statement prefixes occurs at or before p (T-SQL batches need no ;)."""
            return not prefixes or any(st.match(r, s) is not None for r in range(p + 1) for s in prefixes)

        def definition(p, label):
            """A column definition at p: name, then a type."""
            p = st.skip(p, hl.get("name_skip"))
            if st.up(p) in not_columns:
                return
            q = mark_name(p, label)
            if q != p:
                mark_type(q, label)

        def definitions(q, label):
            """A column definition at each item of the list whose parenthesis opens at q."""
            depth, item_start = 0, q + 1
            for r in range(q, len(st)):
                t = st.text(r) if st.kind(r) == "punctuation" else None
                if t == "(":
                    depth += 1
                elif t == ")":
                    depth -= 1
                    if depth == 0:
                        break
                elif t == "," and depth == 1:
                    item_start = r + 1
                if r == item_start and depth == 1:
                    definition(r, label)

        # 1. type positions
        for n, entry in enumerate(hl.get("type_after", [])):
            for p in range(len(st)):
                names: list[int] = []
                q = st.match(p, entry["after"], names)
                if q is not None and q < len(st) and after_prefix(entry.get("in"), p):
                    for r in names:
                        mark_name(r, f"type_after[{n}]")
                    mark_type(q, f"type_after[{n}]", entry.get("usage", "column"))
        for n, entry in enumerate(hl.get("types_in_calls", [])):
            for p in range(len(st) - 1):
                if st.up(p) != entry["function"].upper() or st.text(p + 1) != "(":
                    continue
                depth, arg, q = 0, 1, p + 1
                while q < len(st):
                    t = st.text(q) if st.kind(q) == "punctuation" else None
                    if t == "(":
                        depth += 1
                    elif t == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    elif t == "," and depth == 1:
                        arg += 1
                        if entry.get("argument") == arg:
                            mark_type(q + 1, f"types_in_calls[{n}]", "cast")
                    elif depth == 1 and "after" in entry and st.match(q, entry["after"]) is not None:
                        mark_type(st.match(q, entry["after"]), f"types_in_calls[{n}]", "cast")
                    if depth == 1 and q == p + 1 and entry.get("argument") == 1:
                        mark_type(q + 1, f"types_in_calls[{n}]", "cast")
                    q += 1
        for n, prefix in enumerate(hl.get("column_lists", [])):
            for p in range(len(st)):
                q = st.match(p, prefix)
                if q is None:
                    continue
                q = st.skip(q, hl.get("name_skip"))
                q = mark_name(q, f"column_lists[{n}]")
                if q >= len(st) or st.text(q) != "(":
                    continue
                definitions(q, f"column_lists[{n}]")
        for n, prefix in enumerate(hl.get("parameter_lists", [])):
            for p in range(len(st)):
                q = st.match(p, prefix)
                if q is None:
                    continue
                q = st.skip(q, hl.get("name_skip"))
                q = st.name_end(q) or q  # an optional name, left to the other rules
                if q < len(st) and st.text(q) == "(":
                    definitions(q, f"parameter_lists[{n}]")
        for n, entry in enumerate(hl.get("definition_after", [])):
            for p in range(len(st)):
                names: list[int] = []
                q = st.match(p, entry["after"], names)
                if q is not None and q < len(st) and q not in fixed and after_prefix(entry.get("in"), p):
                    for r in names:
                        mark_name(r, f"definition_after[{n}]")
                    definition(q, f"definition_after[{n}]")

        # 2. names after a word sequence
        for n, entry in enumerate(hl.get("names_after", [])):
            seq, unless, calls = _names_entry(entry)
            for p in range(len(st)):
                names: list[int] = []
                q = st.match(p, seq, names)
                if q is None or q >= len(st) or q in fixed or (p and st.up(p - 1) in unless):
                    continue
                for r in names:
                    mark_name(r, f"names_after[{n}]")
                start = st.skip(q, hl.get("name_skip"))
                end = mark_name(start, f"names_after[{n}]", calls)
                # a parenthesised list of plain names right after the name (INSERT INTO t (a, b), ON t (c))
                if (hl.get("name_lists") and end != start and end < len(st) and st.text(end) == "("
                        and not (calls and call_follows(end - 1))):
                    r, listed = end + 1, []
                    while r + 1 < len(st) and st.is_name(r) and st.text(r + 1) in (",", ")"):
                        listed.append(r)
                        if st.text(r + 1) == ")":
                            break
                        r += 2
                    if listed and st.text(listed[-1] + 1) == ")":
                        for r in listed:
                            set_class(r, "identifier", "name_lists")

        # 3. words next to the qualifier (a word after it followed by the call parenthesis is left to the call rule)
        dot = hl.get("qualifier")
        if dot:
            for p in range(len(st)):
                if st.text(p) != dot or st.kind(p) != "punctuation":
                    continue
                if p > 0 and st.is_name(p - 1):
                    set_class(p - 1, "identifier", "qualifier")
                if p + 1 < len(st) and st.is_name(p + 1) and not call_follows(p + 1):
                    set_class(p + 1, "identifier", "qualifier", reserved_too=bool(hl.get("qualifier_reserved")))

        # the host of an account name (user@localhost): lexed as a variable, but no variable directly follows a name.
        # The first word of a statement is no account (DO@a := 1)
        if hl.get("hosts"):
            for p in range(2, len(st)):
                it, prev = st.item(p), st.item(p - 1)
                if (it.token.kind == "variable" and not st.text(p).startswith("@@") and prev.end == it.start
                        and prev.token.kind in ("word", "identifier", "string") and prev.cls != "keyword.reserved"):
                    it.cls = "identifier"
                    fixed.add(p)
                    fired.add("hosts")
                    set_class(p - 1, "identifier", "hosts")

        # 4. calls: a word directly followed by the call parenthesis; a type spelling after a name or variable is a
        #    typed definition (a parameter, a DECLARE), not a call
        #    No call: right after an operand (t VALUES(1), id IN(1), INT IDENTITY(1, 1), ) FILTER(), before THEN / DO
        #    after the parenthesis (IF(a > 1) THEN), in a statement starting with a no_calls_in sequence (GRANT).
        no_calls = any(st.match(0, s) is not None for s in hl.get("no_calls_in", []))

        def operand_before(p):
            if p == 0:
                return False
            prev = st.item(p - 1)
            return (prev.token.kind in ("number", "string", "identifier")
                    or (prev.cls == "identifier" and st.up(p - 1) not in grammar_words)
                    or prev.cls in ("identifier.quoted", "type")
                    or (prev.token.kind == "punctuation" and st.text(p - 1) == ")"))

        def control_flow(p):
            depth, q = 0, p + 1
            while q < len(st):
                depth += {"(": 1, ")": -1}.get(st.text(q), 0) if st.kind(q) == "punctuation" else 0
                q += 1
                if depth == 0:
                    break
            return st.up(q) in ("THEN", "DO")

        if paren:
            for p in range(len(st) - 1):
                it = st.item(p)
                reserved_function = it.cls == "keyword.reserved" and st.up(p) in function_names
                if p in fixed or it.token.kind != "word" or not call_follows(p) \
                        or (it.cls not in NAME_CLASSES and not reserved_function):
                    continue
                prev = st.item(p - 1) if p else None
                if prev and (prev.cls in ("identifier", "identifier.quoted") or prev.token.kind == "variable") \
                        and mark_type(p, "call"):
                    continue  # a typed definition: a numeric(10,2), @v varchar(10)
                if no_calls or operand_before(p) or control_flow(p):
                    continue
                if reserved_function:
                    it.cls = "function"  # a reserved word that the function list has (left(, MySQL INSERT( / IF()
                    fixed.add(p)
                    fired.add("call")
                    continue
                set_class(p, "function", "call")

        # 5. a non-reserved word between two tokens that leave only an operand there: a column name
        op = hl.get("operand_names")
        if op and any(st.match(0, s) is not None for s in op["in"]):
            before, after = ({w.upper() for w in op[k]} for k in ("before", "after"))
            keep = {w.upper() for w in op.get("not", [])}

            def listed(p, words):
                if p == len(st):
                    return "$END" in words
                if st.item(p).cls == "operator":
                    return "$OPERATOR" in words
                return st.kind(p) in ("word", "punctuation") and p not in named and st.text(p).upper() in words

            # a word that is a name itself (t.set, a column called end) is no context for its neighbour
            named = {p for p in range(len(st)) if st.word(p) and st.item(p).cls not in ("keyword.reserved", "keyword.nonreserved")}
            for p in range(1, len(st)):
                if (st.item(p).cls == "keyword.nonreserved" and p not in fixed and st.up(p) not in keep
                        and listed(p - 1, before) and listed(p + 1, after)
                        and not any(p >= len(s) and st.match(p - len(s), s) == p for s in op.get("unless_after", []))):
                    set_class(p, "identifier", "operand_names")
    return fired


def rule_labels(rules: dict) -> list[str]:
    hl = rules.get("highlight", {})
    out = [k for k in ("qualifier", "hosts", "call", "name_lists", "operand_names") if hl.get(k)]
    for key in ("names_after", "type_after", "types_in_calls", "column_lists", "parameter_lists", "definition_after"):
        out += [f"{key}[{n}]" for n in range(len(hl.get(key, [])))]
    return out


def operand_words(rules: dict) -> set[str]:
    """The words around an operand (operand_names); checked against the keyword lists too, as a loose expression
    grammar names no operators (MariaDB)."""
    op = rules.get("highlight", {}).get("operand_names", {})
    return {w.upper() for w in op.get("before", []) + op.get("after", []) if w[:1].isalpha()}


def rule_words(rules: dict) -> set[str]:
    """Every word that makes a rule apply (checked against the grammars' keywords). Function names (CAST) belong to
    the function catalogue; not_names / unless_after only keep rules from applying."""
    hl = rules.get("highlight", {})
    seqs = [_names_entry(e)[0] for e in hl.get("names_after", [])]
    seqs += list(hl.get("column_lists", [])) + list(hl.get("parameter_lists", [])) + list(hl.get("name_skip", []))
    seqs += [e["after"] for e in hl.get("type_after", []) + hl.get("definition_after", [])]
    seqs += [s for e in hl.get("type_after", []) + hl.get("definition_after", []) for s in e.get("in", [])]
    seqs += [e.get("after", []) for e in hl.get("types_in_calls", [])]
    op = hl.get("operand_names", {})
    seqs += list(op.get("in", []))
    words = {w.upper() for s in seqs for w in s if w[:1].isalpha()}
    words |= {w.upper() for w in hl.get("not_columns", [])}
    comp = rules.get("completion", {})
    words |= {w.upper() for cl in comp.get("clauses", []) for s in cl["open"] for w in s if w[:1].isalpha()}
    words |= {w.upper() for s in comp.get("skip", []) for w in s if w[:1].isalpha()}
    words |= {w.upper() for key in ("not_alias", "stop", "set_operators") for w in comp.get(key, [])}
    return words
