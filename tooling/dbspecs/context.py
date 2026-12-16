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


def _type_spellings(specs: Specs, engine: str, version: str) -> list[tuple[str, ...]]:
    from .types import resolve_list

    doc = resolve_list(specs, engine, version) if engine in specs.docs["types"] else None
    if not doc:
        return []
    return sorted({tuple(t["name"].upper().split()) for t in doc["types"]}, key=len, reverse=True)


class _Statement:
    """The significant items (no comments) of one statement, with matching helpers."""

    def __init__(self, items, idx, sql):
        self.items, self.idx, self.sql = items, idx, sql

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
        while q + 1 < len(self) and self.text(q) == "." and self.is_name(q + 1):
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


def apply(specs: Specs, engine: str, version: str, sql: str, items: list) -> set[str]:
    """Refine the classes of `items` (Classified, whitespace left out) in place; returns the labels of the rules that
    changed a class (for the corpus coverage check)."""
    rules = rules_for(specs, engine)
    if not rules:
        return set()
    hl = rules.get("highlight", {})
    types = _type_spellings(specs, engine, version)
    fired: set[str] = set()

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
        st = _Statement(items, idx, sql)
        fixed: set[int] = set()  # positions decided by a rule

        def set_class(p, cls, label):
            it = st.item(p)
            if p in fixed:
                return
            fixed.add(p)
            # a type position is decided: a type spelling there is a type even when it is a reserved word (INT)
            if (it.cls in NAME_CLASSES or (cls == "type" and it.cls == "keyword.reserved")) and it.cls != cls:
                it.cls = cls
                fired.add(label)
            elif it.cls in NAME_CLASSES or it.cls == "identifier.quoted":
                fired.add(label)

        def mark_name(p, label):
            q = st.name_end(p)
            if q is None:
                return p
            for r in range(p, q):
                if st.is_name(r):
                    set_class(r, "identifier", label)
            return q

        def mark_type(p, label):
            """The longest type spelling at p (word tokens) becomes type; True if one matched."""
            for spelling in types:
                if all(st.up(p + k) == w for k, w in enumerate(spelling)):
                    for k in range(len(spelling)):
                        set_class(p + k, "type", label)
                    fired.add(label)
                    return True
            return False

        def starts(prefixes):
            return not prefixes or any(st.match(0, s) is not None for s in prefixes)

        def definition(p, label):
            """A column definition at p: name, then a type."""
            if st.up(p) in {w.upper() for w in hl.get("not_columns", [])}:
                return
            q = mark_name(p, label)
            if q != p:
                mark_type(q, label)

        # 1. type positions
        for n, entry in enumerate(hl.get("type_after", [])):
            if not starts(entry.get("in")):
                continue
            for p in range(len(st)):
                names: list[int] = []
                q = st.match(p, entry["after"], names)
                if q is not None and q < len(st):
                    for r in names:
                        mark_name(r, f"type_after[{n}]")
                    mark_type(q, f"type_after[{n}]")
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
                            mark_type(q + 1, f"types_in_calls[{n}]")
                    elif depth == 1 and "after" in entry and st.match(q, entry["after"]) is not None:
                        mark_type(st.match(q, entry["after"]), f"types_in_calls[{n}]")
                    if depth == 1 and q == p + 1 and entry.get("argument") == 1:
                        mark_type(q + 1, f"types_in_calls[{n}]")
                    q += 1
        for n, prefix in enumerate(hl.get("column_lists", [])):
            q = st.match(0, prefix)
            if q is None:
                continue
            q = st.skip(q, hl.get("name_skip"))
            q = mark_name(q, f"column_lists[{n}]")
            if q >= len(st) or st.text(q) != "(":
                continue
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
                    definition(r, f"column_lists[{n}]")
        for n, entry in enumerate(hl.get("definition_after", [])):
            if not starts(entry.get("in")):
                continue
            for p in range(len(st)):
                names: list[int] = []
                q = st.match(p, entry["after"], names)
                if q is not None and q < len(st) and q not in fixed:
                    for r in names:
                        mark_name(r, f"definition_after[{n}]")
                    definition(q, f"definition_after[{n}]")

        # 2. names after a word sequence
        for n, seq in enumerate(hl.get("names_after", [])):
            for p in range(len(st)):
                names: list[int] = []
                q = st.match(p, seq, names)
                if q is None or q >= len(st) or q in fixed:
                    continue
                for r in names:
                    mark_name(r, f"names_after[{n}]")
                end = mark_name(st.skip(q, hl.get("name_skip")), f"names_after[{n}]")
                # a parenthesised list of plain names right after the name (INSERT INTO t (a, b), ON t (c))
                if hl.get("name_lists") and end < len(st) and st.text(end) == "(" and end not in fixed:
                    r, listed = end + 1, []
                    while r + 1 < len(st) and st.is_name(r) and st.text(r + 1) in (",", ")"):
                        listed.append(r)
                        if st.text(r + 1) == ")":
                            break
                        r += 2
                    if listed and st.text(listed[-1] + 1) == ")":
                        for r in listed:
                            set_class(r, "identifier", "name_lists")

        # 3. words next to the qualifier
        dot = hl.get("qualifier")
        if dot:
            for p in range(len(st)):
                if st.text(p) != dot or st.kind(p) != "punctuation":
                    continue
                for r in (p - 1, p + 1):
                    if 0 <= r < len(st) and st.is_name(r):
                        set_class(r, "identifier", "qualifier")

        # 4. calls: a word directly followed by the call parenthesis
        paren = hl.get("call")
        if paren:
            for p in range(len(st) - 1):
                it, nxt = st.item(p), st.item(p + 1)
                if (p not in fixed and it.token.kind == "word" and it.cls in NAME_CLASSES
                        and st.text(p + 1) == paren and nxt.start == it.end):
                    set_class(p, "function", "call")
    return fired


def rule_labels(rules: dict) -> list[str]:
    hl = rules.get("highlight", {})
    out = [k for k in ("qualifier", "call", "name_lists") if hl.get(k)]
    for key in ("names_after", "type_after", "types_in_calls", "column_lists", "definition_after"):
        out += [f"{key}[{n}]" for n in range(len(hl.get(key, [])))]
    return out


def rule_words(rules: dict) -> set[str]:
    """Every word the rules name (checked against the grammars' keywords)."""
    hl = rules.get("highlight", {})
    seqs = list(hl.get("names_after", [])) + list(hl.get("column_lists", [])) + list(hl.get("name_skip", []))
    seqs += [e["after"] for e in hl.get("type_after", []) + hl.get("definition_after", [])]
    seqs += [s for e in hl.get("type_after", []) + hl.get("definition_after", []) for s in e.get("in", [])]
    seqs += [e.get("after", []) for e in hl.get("types_in_calls", [])]
    words = {w.upper() for s in seqs for w in s if w[:1].isalpha()}
    words |= {w.upper() for w in hl.get("not_columns", [])}  # function names (CAST) belong to the function catalogue
    return words
