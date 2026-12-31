"""The regex dialect of the specs: a portable subset (see README, "Regular expressions").

Consumers compile spec regexes with their own engine (Python re here, Rust regex in libdbspec, .NET, Java,
TRegExpr, ...). Only constructs that mean the same in all of them are allowed; check_pattern() reports the rest.
"""

from __future__ import annotations

import re
import string

# Escapes of ASCII punctuation are literals everywhere; letters and digits after a backslash are not
# (\w \d \s \b differ in their Unicode definitions, \1 is a back-reference, \p / \N / \U / \A / \Z are
# engine-specific).
_PUNCT = set(string.punctuation)
_HEX = set(string.hexdigits)

# Where the specs carry regexes, and how many capture groups each kind of field has (positional, in order).
FIELDS = {
    "engine": [("identification.version_pattern", 3),            # groups 1-3: major, minor, patch
               ("protocols[].connection.tls_query.encrypted", 0)],
    "lexical": [("identifiers.unquoted_pattern", 0), ("identifiers.word_pattern", 0), ("identifiers.older_word_patterns[].pattern", 0), ("extra_whitespace", 0), ("whitespace", 0), ("parameters[].pattern", 0),
                ("variables[].pattern", 0), ("numbers[].pattern", 0), ("identifiers.quotes[].prefix_pattern", 0),
                ("identifiers.quotes[].tag", 0), ("identifiers.quotes[].escape_clause.character", 0), ("strings[].prefix_pattern", 0), ("strings[].tag", 0)],
    "syntax": [("grammars.*.word_pattern", 0)],
}


def _escape(p: str, i: int) -> tuple[int, str | None]:
    """Check the escape at p[i] == '\\'; return (index after it, problem or None)."""
    if i + 1 >= len(p):
        return i + 1, "trailing backslash"
    c = p[i + 1]
    if c in _PUNCT or c in "tnr":
        return i + 2, None
    if c == "u":
        digits = p[i + 2:i + 6]
        if len(digits) == 4 and all(d in _HEX for d in digits):
            return i + 6, None
        return i + 2, "\\u needs exactly four hex digits (\\uXXXX)"
    if c == "x":
        digits = p[i + 2:i + 4]
        if len(digits) == 2 and all(d in _HEX for d in digits):
            return i + 4, None
        return i + 2, "\\x needs exactly two hex digits (\\xHH)"
    return i + 2, (f"escape \\{c} is not portable (shorthand classes, word boundaries, back-references and "
                   f"anchors differ between engines; write a character class such as [0-9] or [A-Za-z0-9_])")


def _reaches_bmp_end(p: str, i: int) -> bool:
    """Whether the character at p[i], literal or \\uXXXX, is U+FFFD or later in the BMP (the upper end of a range)."""
    if p[i:i + 2] == "\\u":
        digits = p[i + 2:i + 6]
        return len(digits) == 4 and all(d in _HEX for d in digits) and int(digits, 16) >= 0xFFFD
    return i < len(p) and 0xFFFD <= ord(p[i]) <= 0xFFFF


def check_pattern(p: str, groups: int = 0) -> list[str]:
    """Problems of one spec regex; empty if it is within the portable subset."""
    problems: list[str] = []
    i, n = 0, len(p)
    captures = 0
    after_quantifier = False
    while i < n:
        c = p[i]
        if c == "\\":
            i, problem = _escape(p, i)
            if problem:
                problems.append(problem)
            after_quantifier = False
            continue
        if c == "[":
            i += 1
            if i < n and p[i] == "^":
                i += 1
            if i < n and p[i] == "]":
                problems.append("a ']' that starts a class must be escaped (\\])")
            while i < n and p[i] != "]":
                if p[i] == "\\":
                    i, problem = _escape(p, i)
                    if problem:
                        problems.append(problem)
                    continue
                if p[i] == "[":
                    problems.append("unescaped '[' inside a class (nested classes and [:posix:] are not portable)")
                if p[i] == "-" and not re.search(r"\[\^?$", p[:i]) and _reaches_bmp_end(p, i + 1):
                    problems.append("a range up to the end of the BMP (\\uFFFD and later) leaves out the characters above it (emoji) in engines that work on "
                                    "code points; exclude the ASCII characters that do not fit instead ([^\\x00-\\x2F...])")
                if p[i:i + 2] in ("&&", "--", "~~"):
                    problems.append(f"'{p[i:i + 2]}' inside a class is a set operation in some engines; escape it")
                    i += 1
                i += 1
            if i >= n:
                problems.append("unterminated character class")
            i += 1
            after_quantifier = False
            continue
        if c == "(":
            if p.startswith("(?:", i):
                i += 3
            elif p.startswith("(?", i):
                kind = {"(?=": "look-ahead", "(?!": "look-ahead", "(?<=": "look-behind", "(?<!": "look-behind",
                        "(?P<": "a named group", "(?<": "a named group", "(?'": "a named group",
                        "(?P=": "a back-reference", "(?(": "a conditional", "(?>": "an atomic group",
                        "(?#": "a comment"}
                found = next((v for k, v in kind.items() if p.startswith(k, i)), "an inline flag")
                problems.append(f"{found} is not portable" + (
                    " (use a plain group: capture groups are positional)" if found == "a named group" else ""))
                i += 2
            else:
                captures += 1
                i += 1
            after_quantifier = False
            continue
        if c in "*+?":
            if after_quantifier and c == "+":
                problems.append("possessive quantifiers (*+, ++, ?+, {n}+) are not portable")
            # a lazy '?' after a quantifier is fine; it ends the quantifier
            after_quantifier = c != "?" or not after_quantifier
            i += 1
            continue
        if c == "{":
            m = re.match(r"\{\d+(,\d*)?\}", p[i:])
            if not m:
                problems.append("a literal '{' must be escaped (\\{)")
                i += 1
                continue
            i += m.end()
            after_quantifier = True
            continue
        after_quantifier = False
        i += 1

    if captures != groups:
        if groups:
            problems.append(f"needs exactly {groups} capture group(s), has {captures}")
        else:
            problems.append(f"has {captures} capture group(s); use (?:...) - this field defines no groups")
    if not problems:
        try:
            re.compile(p)
        except re.error as exc:
            problems.append(f"does not compile: {exc}")
    return list(dict.fromkeys(problems))


def _values(doc, path: str):
    """Yield (location, value) for a FIELDS path: dots, '[]' for every list item, '*' for every dict value."""
    def walk(node, parts, loc):
        if not parts:
            if isinstance(node, str):
                yield loc, node
            return
        part, rest = parts[0], parts[1:]
        many = part.endswith("[]")
        key = part.removesuffix("[]")
        if key == "*":
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from walk(v, rest, f"{loc}/{k}")
            return
        if not isinstance(node, dict) or key not in node:
            return
        node = node[key]
        if many:
            for idx, item in enumerate(node or []):
                yield from walk(item, rest, f"{loc}/{key}/{idx}")
        else:
            yield from walk(node, rest, f"{loc}/{key}")
    yield from walk(doc, path.split("."), "")


def check_specs(specs) -> list[str]:
    errors = []
    for kind, fields in FIELDS.items():
        for doc_id, doc in specs.docs[kind].items():
            rel = specs.path(kind, doc_id).relative_to(specs.root)
            for path, groups in fields:
                for loc, value in _values(doc, path):
                    for problem in check_pattern(value, groups):
                        errors.append(f"{rel}: {loc.lstrip('/')}: regex {value!r}: {problem}")
    return errors
