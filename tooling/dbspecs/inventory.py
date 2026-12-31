"""Feature inventories: what an engine version has, derived mechanically from its own sources.

An inventory lists every keyword and every keyword-bearing grammar production of the engine's
parsers (from the Bison/Flex sources at the exact build commit) plus every entry of the official
reference index (names and links only). `inventory/<engine>/scope.yaml` classifies each item:
covered by a spec, planned, out of scope (with a reason) or open. `validate` fails on items that
no scope rule classifies, so nothing can be left out silently.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
from functools import lru_cache
import re
import urllib.request
from pathlib import Path

import yaml

from .specs import ROOT, load_yaml

INVENTORY_DIR = ROOT / "inventory"
CACHE_DIR = ROOT / "dist" / "cache"

# parser id -> (grammar file, lexer file); error prefixes P01, P02, P03 ... name the parser
MANTICORE_PARSERS = {
    "sphinxql": ("src/sphinxql.y", "src/sphinxql.l"),
    "sphinxql_second": ("src/sphinxql_second.y", "src/sphinxql_second.l"),
    "sphinxql_extra": ("src/sphinxql_extra.y", "src/sphinxql_extra.l"),
    "sphinxql_debug": ("src/sphinxql_debug.y", "src/sphinxql_debug.l"),
    "ddl": ("src/ddl.y", "src/ddl.l"),
    "sphinxexpr": ("src/sphinxexpr.y", "src/sphinxexpr.l"),
    "sphinxquery": ("src/sphinxquery/sphinxquery.y", None),
}
MANTICORE_REPO = "manticoresoftware/manticoresearch"
MANTICORE_DOCS_INDEX = "manual/english/References.md"


# --- sources ---------------------------------------------------------------------------

def fetch(repo: str, commit: str, path: str) -> str:
    """Raw file at a commit, cached under dist/cache (read as text only, never executed)."""
    target = CACHE_DIR / repo.replace("/", "_") / commit / path
    if not target.exists():
        url = f"https://raw.githubusercontent.com/{repo}/{commit}/{path}"
        with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 - fixed https host
            data = resp.read()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return target.read_text(encoding="utf-8", errors="replace")


def resolve_commit(repo: str, short: str) -> str:
    """The commit of a tag or branch. A release tag does not move, so it is cached under dist/cache (the GitHub API
    allows 60 unauthenticated requests an hour); branches (main) are asked every time."""
    import json
    target = CACHE_DIR / repo.replace("/", "_") / "refs" / f"{short}.sha"
    if target.exists() and short != "main":
        return target.read_text().strip()
    url = f"https://api.github.com/repos/{repo}/commits/{short}"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        sha = json.load(resp)["sha"]
    if re.fullmatch(r"[A-Za-z_-]+-[0-9][0-9.]*", short):  # a release tag (mysql-8.4.13, mariadb-10.6.28)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(sha + "\n")
    return sha


# --- Bison / Flex ----------------------------------------------------------------------

def _strip_c(text: str) -> str:
    """Remove C comments, string/char literals' braces stay intact for the action stripper."""
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", text)


def _strip_actions(text: str) -> str:
    out, depth, i, n = [], 0, 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "'" and i + 2 < n and text[i + 2] == "'":  # char literal like '{' in the grammar
            if depth == 0:
                out.append(text[i:i + 3])
            i += 3
            continue
        if ch == '"' and depth > 0:  # string inside an action
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
        i += 1
    return "".join(out)


def parse_bison(text: str) -> dict[str, list[list[str]]]:
    """rule -> alternatives (token lists). Only the rules section between the first two %%."""
    parts = text.split("\n%%")
    body = parts[1] if len(parts) > 1 else text
    # alternatives that only exist to raise a parse error (MariaDB: LIMIT ROWS EXAMINED in DELETE)
    body = re.sub(r"\|[^|;{}]*\{\s*thd->parse_error\(\);\s*MYSQL_YYABORT;\s*\}", " ", body)
    body = _strip_actions(_strip_c(body))
    body = re.sub(r"%prec\s+\S+|%empty", " ", body)
    rules: dict[str, list[list[str]]] = {}
    # rule headers start a line; the closing ';' is optional in Bison (MySQL omits it)
    heads = list(re.finditer(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*:(?!:)", body, re.M))
    for k, m in enumerate(heads):
        name = m.group(1)
        rhs = body[m.end():heads[k + 1].start() if k + 1 < len(heads) else len(body)]
        rhs = re.sub(r";\s*$", "", rhs.rstrip())
        # tokenize first, then split on bare '|' (a quoted '|' is the bitwise / full-text OR token)
        tokens = re.findall(r"'[^']'|'\\.'|[A-Za-z_][A-Za-z0-9_]*|\|", rhs)
        alts, cur = [], []
        for t in tokens:
            if t == "|":
                alts.append(cur)
                cur = []
            else:
                cur.append(t)
        alts.append(cur)
        rules.setdefault(name, []).extend(alts)
    return rules


def parse_lemon(text: str) -> dict[str, list[list[str]]]:
    """Lemon grammar (SQLite parse.y): lhs(A) ::= SYM(X) other. {action} - rule -> alternatives.
    Directives (%type, %include {...}, %ifdef ...) and actions are dropped; X|Y multi-terminals
    stay one token. Optional SQLITE_OMIT_* blocks are kept (default builds have them)."""
    body = _strip_actions(_strip_c(text))
    # remember which lines sit inside %ifdef / %if SQLITE_ENABLE_* (features of some builds only)
    lines, stack, cond_at = body.splitlines(keepends=True), [], []
    for line in lines:
        m = re.match(r"^%(ifdef|ifndef|if|else|endif)\b\s*(.*)", line)
        if m:
            if m.group(1) in ("ifdef", "if"):
                flag = re.search(r"SQLITE_ENABLE_\w+", m.group(2))
                stack.append(flag.group(0) if flag else None)
            elif m.group(1) == "ifndef":
                stack.append(None)
            elif m.group(1) == "else" and stack:
                stack[-1] = None  # the branch without the option is the standard form
            elif m.group(1) == "endif" and stack:
                stack.pop()
            cond_at.append(None)
            continue
        cond_at.append(next((c for c in reversed(stack) if c), None))
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    body = re.sub(r"(?m)^%.*$", lambda m: " " * len(m.group(0)), body)
    rules: dict[str, list[list[str]]] = {}
    unconditional: set = set()
    import bisect
    for m in re.finditer(r"([a-z_][a-z0-9_]*)(?:\(\w+\))?\s*::=([^.]*)\.", body):
        rhs = re.sub(r"\(\w+\)", "", m.group(2))
        toks = re.findall(r"[A-Za-z_][A-Za-z0-9_]*(?:\|[A-Za-z_][A-Za-z0-9_]*)*", rhs)
        alt = [f"'{LEMON_PUNCT[t]}'" if t in LEMON_PUNCT else t for t in toks]
        rules.setdefault(m.group(1), []).append(alt)
        cond = cond_at[bisect.bisect_right(offsets, m.start()) - 1] if lines else None
        key = (m.group(1), tuple(alt))
        if cond and key not in unconditional:
            LEMON_CONDITIONS[key] = cond
        elif not cond:  # the same form also exists without the option
            unconditional.add(key)
            LEMON_CONDITIONS.pop(key, None)
    return rules


# (rule, alternative) -> compile option the alternative depends on (filled by parse_lemon)
LEMON_CONDITIONS: dict[tuple[str, tuple[str, ...]], str] = {}


# SQLite token names of punctuation and operators -> the characters they stand for
LEMON_PUNCT = {"LP": "(", "RP": ")", "SEMI": ";", "COMMA": ",", "DOT": ".", "EQ": "=", "NE": "<>", "LT": "<", "GT": ">",
               "LE": "<=", "GE": ">=", "PLUS": "+", "MINUS": "-", "STAR": "*", "SLASH": "/", "REM": "%", "CONCAT": "||",
               "BITAND": "&", "BITOR": "|", "BITNOT": "~", "LSHIFT": "<<", "RSHIFT": ">>", "PTR": "->"}


def lemon_values(text: str) -> dict[str, list[str]]:
    """rule -> words its actions compare a name with: sqlite3_strnicmp(X.z,"rowid",5) (WITHOUT ROWID, STRICT)."""
    out: dict[str, list[str]] = {}
    body = _strip_c(text)
    heads = list(re.finditer(r"(?m)^([a-z_][a-z0-9_]*)(?:\(\w+\))?\s*::=", body))
    for k, m in enumerate(heads):
        chunk = body[m.end():heads[k + 1].start() if k + 1 < len(heads) else len(body)]
        names = [n.upper() for n in re.findall(r'sqlite3_strnicmp\([^,]+,\s*"(\w+)"', chunk)]
        if names:
            out.setdefault(m.group(1), [])
            out[m.group(1)] += [n for n in dict.fromkeys(names) if n not in out[m.group(1)]]
    return out


def parse_flex_keywords(text: str) -> dict[str, str]:
    """TOK_X -> keyword text, from lexer lines like  "SELECT"  { ... return TOK_SELECT; }"""
    out = {}
    # "SELECT" { ... return TOK_SELECT; }  and multi-word tokens like  "MODIFY"[ \t\n\r]+"COLUMN"
    word = r'"[A-Za-z_][A-Za-z0-9_]*"'
    for m in re.finditer(rf'^({word}(?:(?:\[[^\]]*\]\+|\{{SPACE\}}\+){word})*)\s*\{{[^\n]*?return\s+(TOK_[A-Z0-9_]+)',
                         text, re.M):
        words = re.findall(r'"([A-Za-z_][A-Za-z0-9_]*)"', m.group(1))
        out.setdefault(m.group(2), " ".join(w.upper() for w in words))
    return out


def parse_bison_token_aliases(text: str) -> dict[str, str]:
    """%token TOK_X "alias" declarations (keyword aliases where the lexer is not keyword-driven)."""
    return {m.group(1): m.group(2) for m in re.finditer(r'%token\s+(?:<\w+>\s+)?(TOK_[A-Z0-9_]+)\s+"([^"]+)"', text)}


def _render(tokens: list[str], keywords: dict[str, str]) -> tuple[str, list[str]]:
    words, kws = [], []
    for t in tokens:
        if "|" in t and not t.startswith("'"):  # Lemon multi-terminal ID|INDEXED
            parts = [LEMON_PUNCT.get(p) or keywords.get(p) or f"<{p.lower()}>" for p in t.split("|")]
            words.append("|".join(parts))
            kws += [keywords[p] for p in t.split("|") if p in keywords]
            continue
        if t in keywords:
            words.append(keywords[t])
            kws.append(keywords[t])
        elif t.startswith("'"):
            words.append(t.strip("'"))
        elif t in SIGIL_TOKENS:
            words.append(SIGIL_TOKENS[t])
        elif t in OPERATOR_TOKENS:
            words.append(OPERATOR_TOKENS[t])
        elif t.startswith("TOK_"):
            words.append(f"<{t[4:].lower()}>")
        else:
            words.append(f"<{t}>")
    return " ".join(words), kws


def _is_keyword_list(alts: list[list[str]], keywords: dict[str, str]) -> bool:
    """Rules like 'these keywords may also be identifiers': every alternative is one keyword token,
    at least one is a plain identifier token or the list is long (reserved_tokens ...)."""
    singles = [a for a in alts if len(a) == 1 and a[0] in keywords]
    others = [a for a in alts if not (len(a) == 1 and a[0] in keywords)]
    if not singles or not all(len(a) == 1 and not a[0].startswith("'") for a in others):
        return False
    # an identifier alternative (TOK_IDENT, another ident rule) next to keywords, or a very long list
    return (bool(others) and len(singles) >= 6) or len(singles) >= 30


def grammar_items(parser: str, grammar: str, lexer: str | None, keywords: dict[str, str] | None = None) -> list[dict]:
    """keywords: TOKEN -> text when the engine has no Flex lexer (MySQL: sql/lex.h)."""
    keywords = keywords if keywords is not None else (parse_flex_keywords(lexer) if lexer else {})
    rules = parse_lemon(grammar) if "::=" in grammar and "%token_prefix" in grammar else parse_bison(grammar)
    items = []
    seen = set()
    for tok, kw in sorted(keywords.items(), key=lambda kv: kv[1]):
        for word in kw.split():  # multi-word tokens (MODIFY COLUMN) are made of keywords
            if word not in seen:
                seen.add(word)
                items.append({"id": f"kw:{word}", "kind": "keyword", "parser": parser})
    # rules that only spell keywords (describe_command: DESC | DESCRIBE): an alternative starting with
    # one is a statement of its own even without a keyword of its own (describe_stmt, explain_stmt)
    keyword_rules = {r for r, alts in rules.items()
                     if alts and all(a and all(t in keywords for t in a) for a in alts)}
    for rule, alts in rules.items():
        if _is_keyword_list(alts, keywords):  # "these keywords may also be identifiers" lists
            continue
        for alt in alts:
            form, kws = _render(alt, keywords)
            punct = {t.strip("'") for t in alt if t.startswith("'")} - {",", ";"}
            punct |= {p for t in alt if "|" in t and not t.startswith("'") for p in t.split("|") if p in LEMON_PUNCT}
            # keyword forms, plus forms with syntax characters (j.a.b, cluster:table, name = (...)) and
            # operator tokens; pure sequences / list recursion of nonterminals are internal structure
            tokens = [t for t in alt if t.startswith("TOK_") and t not in keywords]
            sigil = any(t in SIGIL_TOKENS or t in OPERATOR_TOKENS for t in alt)
            lead = len(alt) > 1 and alt[0] in keyword_rules
            if kws or punct or sigil or lead or (tokens and len(alt) > 1 and not keywords):
                item = {"id": f"{parser}:{rule}: {form}", "kind": "grammar", "parser": parser}
                if LEMON_CONDITIONS.get((rule, tuple(alt))):
                    item["condition"] = LEMON_CONDITIONS[(rule, tuple(alt))]
                items.append(item)
    # names the actions compare an identifier with (ALGORITHM = INSTANT, FORMAT = TREE): words of the
    # language that the grammar itself reads as <ident>
    for rule, names in (lemon_values(grammar) if "%token_prefix" in grammar else identifier_values(grammar)).items():
        for name in names:
            items.append({"id": f"{parser}:{rule}: {name} (name)", "kind": "grammar", "parser": parser})
    return items


def identifier_values(grammar: str) -> dict[str, list[str]]:
    """rule -> names checked with is_identifier($n, "NAME") in its actions (MySQL)."""
    parts = grammar.split("\n%%")
    body = _strip_c(parts[1] if len(parts) > 1 else grammar)
    heads = list(re.finditer(r"^([A-Za-z_][A-Za-z0-9_]*)[ \t]*:(?!:)", body, re.M))
    out: dict[str, list[str]] = {}
    for k, m in enumerate(heads):
        chunk = body[m.end():heads[k + 1].start() if k + 1 < len(heads) else len(body)]
        names = re.findall(r'is_identifier\(\s*\$\d+\s*,\s*"([A-Za-z_][A-Za-z0-9_]*)"', chunk)
        # MariaDB: lex_string_eq(&$3, STRING_WITH_LEN("JSON"))
        names += re.findall(r'lex_string_eq\(\s*&\$\d+\s*,\s*STRING_WITH_LEN\(\s*"([A-Za-z_][A-Za-z0-9_]*)"', chunk)
        # PostgreSQL: strcmp($1, "superuser") == 0
        names += [n.upper() for n in re.findall(r'strcmp\(\s*\$\d+\s*,\s*"([A-Za-z_][A-Za-z0-9_]*)"\s*\)\s*==\s*0', chunk)
                  if not n.startswith("__")]
        if names:
            out.setdefault(m.group(1), [])
            out[m.group(1)] += [n for n in dict.fromkeys(names) if n not in out[m.group(1)]]
    return out


# --- reference index ---------------------------------------------------------------------

def docs_items(markdown: str, base_url: str) -> list[dict]:
    """Every '* [NAME](link)' entry with its section path (names and links only, no prose)."""
    items, path = [], []
    for line in markdown.splitlines():
        h = re.match(r"^(#+)\s*(.*)$", line)
        if h:
            level = len(h.group(1))
            title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h.group(2)).strip()
            path = [p for p in path if p[0] < level] + [(level, title)]
            continue
        m = re.match(r"^\s*\*\s*\[([^\]]+)\]\(([^)]+)\)", line)
        if m and path and not any("old Manticore versions" in t for _, t in path):
            section = " / ".join(t for _, t in path[1:]) or path[0][1]
            name = re.sub(r"%5B", "[", re.sub(r"%5D", "]", m.group(1))).strip()
            items.append({"id": f"docs:{section}: {name}", "kind": "docs",
                          "url": base_url + m.group(2)})
    return items


# --- generation ----------------------------------------------------------------------------

# manual pages whose headings are inventory items (OPTION names, functions, facet / highlight options)
MANTICORE_DOC_PAGES = [
    "manual/english/Searching/Options.md",
    "manual/english/Searching/Faceted_search.md",
    "manual/english/Searching/Highlighting.md",
    "manual/english/Searching/Conversational_search.md",
    "manual/english/Node_info_and_management/SHOW_QUERIES.md",
    "manual/english/Node_info_and_management/KILL.md",
    "manual/english/Functions/*.md",
    # option / parameter names live on these pages (not in the grammar, not in the reference index)
    "manual/english/Searching/Spell_correction.md",
    "manual/english/Searching/Autocomplete.md",
    "manual/english/Searching/KNN.md",
    "manual/english/Searching/Joining.md",
    "manual/english/Searching/Percolate_query.md",
    "manual/english/Searching/Sorting_and_ranking.md",
    "manual/english/Listing_tables.md",
    "manual/english/Creating_a_table/Data_types.md",
    "manual/english/Data_creation_and_modification/Updating_documents/UPDATE.md",
    # session / global variable names, MATCH() escaping, grouping forms, scroll pagination
    "manual/english/Server_settings/Setting_variables_online.md",
    "manual/english/Searching/Full_text_matching/Escaping.md",
    "manual/english/Searching/Grouping.md",
    "manual/english/Searching/Pagination.md",
]
# built-in expression functions: table g_dFuncs, names in comments  { /*"now", */ 0, TOK_FUNC, ...
MANTICORE_FUNC_TABLE = "src/sphinxexpr.cpp"
# tokens that stand for sigil syntax (@@session.x, @var) rather than identifiers
SIGIL_TOKENS = {"TOK_SYSVAR": "@@<sysvar>", "TOK_USERVAR": "@<uservar>"}
# Bison tokens of MySQL / MariaDB that are operators, not keywords: a grammar form using one is a form of its own
OPERATOR_TOKENS = {"JSON_SEPARATOR_SYM": "->", "JSON_UNQUOTED_SEPARATOR_SYM": "->>", "ARROW_SYM": "=>"}
BUDDY_REPO = "manticoresoftware/manticoresearch-buddy"


def _tree(repo: str, ref: str) -> list[str]:
    import json
    url = f"https://api.github.com/repos/{repo}/git/trees/{ref}?recursive=1"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        return [t["path"] for t in json.load(resp)["tree"]]


def page_items(markdown: str, page: str, base_url: str) -> list[dict]:
    """Headings (level 2+) of a manual page: one item per option / function / sub-feature."""
    items, in_code = [], False
    above, previous = "", ""
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_code = not in_code
        m = None if in_code else re.match(r"^(#{1,4})\s+(.+?)\s*$", line)
        title = m.group(2) if m else None
        # a level 2 heading may be underlined instead (Sphinx 3): one line of text after a blank line,
        # then dashes (the lines of a table contain | or several runs of dashes)
        if page == "sphinx3" and not in_code and previous.strip() and not above.strip() and "|" not in previous and re.match(r"^-{4,}\s*$", line):
            title = previous
        above, previous = previous, line
        if title:
            title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).strip()
            rel = page.removeprefix("manual/english/").removesuffix(".md")
            items.append({"id": f"docs-page:{rel}: {title}", "kind": "docs", "url": base_url + rel})
    return items


def function_items(source: str, base_url: str, table: str = "g_dFuncs", source_file: str | None = None) -> list[dict]:
    """Names of the built-in functions from a C++ function table (Manticore g_dFuncs: names in
    comments, the grammar only has TOK_FUNC; MySQL func_array: {"ABS", ...})."""
    start = source.find(table + "[")
    end = source.find("};", start)
    names = re.findall(r'"(\w+)"', source[start:end]) if start >= 0 else []
    return [{"id": f"func:{n.upper()}", "kind": "function",
             "url": base_url + (source_file or MANTICORE_FUNC_TABLE)} for n in dict.fromkeys(names)]


def buddy_items(buddy_commit: str) -> tuple[list[dict], str | None]:
    """One item per Buddy plugin (statements the sidecar handles, outside the C++ grammar)."""
    try:
        ref = resolve_commit(BUDDY_REPO, buddy_commit)
        paths = _tree(BUDDY_REPO, ref)
    except Exception:  # noqa: BLE001 - tag missing: report no plugins rather than guessing
        return [], None
    plugins = sorted({p.split("/")[2] for p in paths if p.startswith("src/Plugin/") and p.count("/") >= 3})
    return [{"id": f"buddy:{name}", "kind": "plugin",
             "url": f"https://github.com/{BUDDY_REPO}/tree/{ref}/src/Plugin/{name}"} for name in plugins], ref


def generate_manticore(version: str, short_commit: str, buddy_commit: str | None = None) -> dict:
    commit = resolve_commit(MANTICORE_REPO, short_commit)
    items: list[dict] = []
    keyword_parsers: dict[str, list[str]] = {}
    for parser, (gfile, lfile) in MANTICORE_PARSERS.items():
        g = fetch(MANTICORE_REPO, commit, gfile)
        lx = fetch(MANTICORE_REPO, commit, lfile) if lfile else None
        for it in grammar_items(parser, g, lx):
            if it["kind"] == "keyword":
                keyword_parsers.setdefault(it["id"], []).append(parser)
            else:
                items.append(it)
    kw_items = [{"id": k, "kind": "keyword", "parsers": v} for k, v in sorted(keyword_parsers.items())]
    base = "https://manual.manticoresearch.com/"
    docs = docs_items(fetch(MANTICORE_REPO, commit, MANTICORE_DOCS_INDEX), base)
    tree = _tree(MANTICORE_REPO, commit)
    pages = sorted({p for pat in MANTICORE_DOC_PAGES for p in tree if fnmatch.fnmatchcase(p, pat)})
    for page in pages:
        docs += page_items(fetch(MANTICORE_REPO, commit, page), page, base)
    funcs = function_items(fetch(MANTICORE_REPO, commit, MANTICORE_FUNC_TABLE),
                           f"https://github.com/{MANTICORE_REPO}/blob/{commit}/")
    plugins, buddy_ref = buddy_items(buddy_commit) if buddy_commit else ([], None)
    unique = {}
    for it in kw_items + sorted(items, key=lambda i: i["id"]) + funcs + docs + plugins:
        unique.setdefault(it["id"], it)
    return {
        "engine": "manticore",
        "version": version,
        "generated_at": dt.date.today().isoformat(),
        "sources": [
            {"kind": "grammar", "repository": MANTICORE_REPO, "commit": commit,
             "files": [f for pair in MANTICORE_PARSERS.values() for f in pair if f] + [MANTICORE_FUNC_TABLE]},
            {"kind": "docs-index", "repository": MANTICORE_REPO, "commit": commit, "files": [MANTICORE_DOCS_INDEX] + pages},
        ] + ([{"kind": "plugins", "repository": BUDDY_REPO, "commit": buddy_ref, "files": ["src/Plugin/*"]}] if buddy_ref else []),
        "notes": [
            "Statements handled by the Buddy sidecar (SHOW QUERIES, SHOW FULL TABLES, CREATE SOURCE / MATERIALIZED VIEW, the information_schema emulation, ...) are not in the C++ grammar: buddy: items name its plugins, the manual pages describe their statements.",
            "Function names come from the C++ function table (func: items). OPTION and setting names are resolved in C++ tables too: docs-page: items (headings of the manual pages) are the source for them. Names that the pages only list inside text or tables (most OPTION names, CALL SUGGEST / AUTOCOMPLETE / KEYWORDS / PQ options, knn() options, ranker names and ranking factors) are not separate items - the specs for them (dml.select, dml.call) must take them from the pages.",
            "Grammar items: alternatives with a keyword, a syntax character or (expression / full-text parsers, which have no keyword lexer) an operator token; plain sequences of nonterminals are internal structure.",
        ],
        "items": list(unique.values()),
    }


MYSQL_REPO = "mysql/mysql-server"
# parser id -> grammar file; keywords come from sql/lex.h (no Flex lexer)
MYSQL_PARSERS = {"sql": "sql/sql_yacc.yy", "hints": "sql/sql_hints.yy"}
MYSQL_KEYWORDS = "sql/lex.h"
MYSQL_FUNC_TABLE = "sql/item_create.cc"


def parse_lex_h(text: str) -> dict[str, tuple[str, str | None]]:
    """TOKEN -> (keyword text, group) from sql/lex.h: SYM = keyword, SYM_HK = keyword that may start
    an optimizer hint, SYM_FN = function-like word (group "function"), SYM_H = hint-only word
    (group "hint"). 5.6 writes { "ADD", SYM(ADD)}; there function words are in a separate sql_functions[]."""
    groups = {"_FN": "function", "_H": "hint", "_HK": None, "": None}
    out = {}
    for m in re.finditer(r'SYM(_FN|_HK|_H)?\(\s*"([^"]+)"\s*,\s*([A-Za-z0-9_]+)\s*\)', text):
        out.setdefault(m.group(3), (m.group(2), groups[m.group(1) or ""]))
    funcs_at = text.find("sql_functions[]")
    for m in re.finditer(r'\{\s*"([^"]+)"\s*,\s*SYM(_FN|_HK|_H)?\(\s*([A-Za-z0-9_]+)', text):
        group = "function" if 0 <= funcs_at < m.start() else groups[m.group(2) or ""]
        out.setdefault(m.group(3), (m.group(1), group))
    return out


def lex_h_words(text: str) -> list[tuple[str, str | None]]:
    """Every (word, group) of sql/lex.h, synonyms included (parse_lex_h keeps one spelling per token)."""
    groups = {"_FN": "function", "_H": "hint", "_HK": None, "": None}
    out = [(m.group(2), groups[m.group(1) or ""])
           for m in re.finditer(r'SYM(_FN|_HK|_H)?\(\s*"([^"]+)"\s*,\s*[A-Za-z0-9_]+\s*\)', text)]
    funcs_at = text.find("sql_functions[]")
    for m in re.finditer(r'\{\s*"([^"]+)"\s*,\s*SYM(_FN|_HK|_H)?\(\s*[A-Za-z0-9_]+', text):
        out.append((m.group(1), "function" if 0 <= funcs_at < m.start() else groups[m.group(2) or ""]))
    return out


HELP_CATEGORIES_SQL = "SELECT help_category_id, name, parent_category_id FROM mysql.help_category"
HELP_TOPICS_SQL = "SELECT help_category_id, name, url FROM mysql.help_topic ORDER BY help_topic_id"


def help_items(categories: list[tuple], topics: list[tuple]) -> list[dict]:
    """Topic names of the server's HELP tables (generated from the reference manual):
    help:<category path>: <topic>. Only names, categories and links are read - never the help text."""
    cats = {int(cid): (name, int(parent)) for cid, name, parent in categories}
    topics = [(int(cid), name, url) for cid, name, url in topics]

    def path(cid):
        name, parent = cats[cid]
        if cid == parent or parent not in cats or cats[parent][0] == "Contents":
            return name
        return f"{path(parent)} / {name}"

    items = []
    for cid, name, url in topics:
        if cats.get(cid, ("",))[0] == "Help Metadata":
            continue
        name = re.sub(r"\\([_*\\\[\]])", r"\1", name).strip()  # MariaDB's KB export escapes markdown: AES\_DECRYPT
        items.append({"id": f"help:{path(cid)}: {name}", "kind": "docs", **({"url": url} if url else {})})
    return items


PRIVILEGES_SQL = "SHOW PRIVILEGES"


def preprocess_bison_ifdef(text: str, keep: str = "MARIADB") -> str:
    """MariaDB's sql_yacc.yy holds both grammars: %ifdef MARIADB ... %else ... %endif ORACLE. The build
    generates sql_yacc.yy (default mode) and sql_yacc_ora.yy from it; keep the default branch."""
    out, stack = [], []
    for line in text.splitlines(keepends=True):
        m = re.match(r"^%(ifdef|else|endif)\b\s*(\w*)", line)
        if m:
            if m.group(1) == "ifdef":
                stack.append(m.group(2) == keep)
            elif m.group(1) == "else" and stack:
                stack[-1] = not stack[-1]
            elif stack:
                stack.pop()
            continue
        if all(stack):
            out.append(line)
    return "".join(out)


MARIADB_REPO = "MariaDB/server"
MARIADB_FUNC_TABLES = [("sql/item_create.cc", "func_array"), ("sql/item_geofunc.cc", "func_array_geom")]


PLUGINS_SQL = ("SELECT PLUGIN_NAME, PLUGIN_TYPE FROM information_schema.PLUGINS "
               "WHERE PLUGIN_TYPE IN ('FUNCTION', 'DATA TYPE') AND PLUGIN_STATUS = 'ACTIVE'")
MARIADB_HINTS = "sql/opt_hints_parser.h"
# data types resolved by name that are neither grammar keywords nor plugins (probed on the server)
MARIADB_BUILTIN_TYPES = [("vector", "VECTOR(3)")]


def generate_mysql(version: str, help_categories: list[tuple], help_topics: list[tuple],
                   privileges: list[tuple] = (), engine: str = "mysql", plugins: list[tuple] = ()) -> dict:
    maria = engine == "mariadb"
    repo = MARIADB_REPO if maria else MYSQL_REPO
    commit = resolve_commit(repo, f"{engine}-{version}")
    lex_text = fetch(repo, commit, MYSQL_KEYWORDS)
    lex = parse_lex_h(lex_text)
    keywords = {tok: text for tok, (text, _g) in lex.items()}
    word_group = {}
    # every spelling, also the synonyms of a token (FIELDS = COLUMNS, SOME = ANY, SQL_TSI_DAY = DAY)
    for text, group in lex_h_words(lex_text):  # a word listed both ways counts as a keyword
        word_group[text] = None if text in word_group and word_group[text] is None else group
    hint_source = None
    if maria:  # 12.x: hand-written hint parser, its keywords are TokenID::keyword_<NAME>
        try:
            hints = fetch(repo, commit, MARIADB_HINTS)
            hint_source = MARIADB_HINTS
            for name in sorted(set(re.findall(r"keyword_([A-Z][A-Z0-9_]*)", hints))):
                word_group.setdefault(name, "hint")
        except Exception:  # noqa: BLE001 - before 12.0
            pass
    items, parsers = [], []
    for parser, gfile in ({"sql": "sql/sql_yacc.yy"} if maria else MYSQL_PARSERS).items():
        try:
            g = fetch(repo, commit, gfile)
        except Exception:  # noqa: BLE001 - sql_hints.yy exists since 5.7
            continue
        parsers.append(gfile)
        if maria:
            g = preprocess_bison_ifdef(g)
        items += [it for it in grammar_items(parser, g, None, keywords) if it["kind"] == "grammar"]
    kw_items = [{"id": f"kw:{w}", "kind": "keyword", **({"group": g} if g else {})} for w, g in sorted(word_group.items())]
    base = f"https://github.com/{repo}/blob/{commit}/"
    func_tables = MARIADB_FUNC_TABLES if maria else [(MYSQL_FUNC_TABLE, "func_array")]
    funcs = [f for file, table in func_tables
             for f in function_items(fetch(repo, commit, file), base, table=table, source_file=file)]
    # MariaDB data type plugins (INET4, INET6, UUID, ...) and the functions they register (INET6_ATON, UUID, ...)
    funcs += [{"id": f"func:{name.upper()}", "kind": "function"} for name, ptype in plugins if ptype == "FUNCTION"]
    types = [{"id": f"type:{name.upper()}", "kind": "type"} for name, ptype in plugins if ptype == "DATA TYPE"]
    docs = help_items(help_categories, help_topics)
    # static privileges are grammar keywords, dynamic ones (8.0+: BACKUP_ADMIN, ...) are only names
    privs = [{"id": f"priv:{row[0].upper().replace(' ', '_')}", "kind": "privilege"} for row in privileges]
    unique = {}
    for it in kw_items + sorted(items, key=lambda i: i["id"]) + funcs + types + privs + docs:
        unique.setdefault(it["id"], it)
    notes = [
        "Keywords: every name in sql/lex.h; group function = function-like word (COUNT, CAST, ...), group hint = word of the optimizer-hint parser only. information_schema.KEYWORDS (MySQL 8.0+) lists neither, so keyword lists leave them out.",
        "func: items are the native functions resolved by name (" + ", ".join(f"{t} in {f}" for f, t in func_tables) + "); functions with their own grammar (CAST, EXTRACT, aggregates, window functions, ...) are grammar items.",
        "priv: items are the privilege names of SHOW PRIVILEGES (static and, since MySQL 8.0, dynamic privileges, which the grammar reads as identifiers); grammar items ending in (name) are words the parser actions compare an identifier with (ALGORITHM = INSTANT, FORMAT = TREE).",
        "help: items are the topics of the server's HELP tables (mysql.help_topic), which are generated from the reference manual - names, categories and links only. Some categories are misfiled upstream (MySQL: JSON functions under Spatial Functions / MBR Functions, 9.x vector functions under Window Functions): classify by topic name.",
    ]
    if maria:
        notes += ["sql_yacc.yy is the default-mode branch of %ifdef MARIADB (sql_mode=ORACLE has its own generated grammar, 10.3 / 10.4 a separate sql_yacc_ora.yy) - Oracle mode is not inventoried.",
                  "Optimizer hints (12.x) have a hand-written parser: their names come from sql/opt_hints_parser.h (keywords with group hint).",
                  "Data type plugins (INET4, INET6, UUID, ...) and the functions plugins register (INET6_ATON, UUID, UUID_v7, ...) are read from information_schema.PLUGINS of the running server (type: and func: items); they are not in sql/item_create.cc.",
                  "ALGORITHM / LOCK values of ALTER TABLE / CREATE INDEX are resolved in C++ (DEFAULT, COPY, INPLACE, NOCOPY, INSTANT; NONE, SHARED, EXCLUSIVE) and have no items; the create-index grammar lists them.",
                  "sql_mode=ORACLE switches to a different grammar (PL/SQL forms, Oracle function overrides): highlighting and autocomplete for such sessions are not covered.",
                  "The HELP tables of 10.11.19 are a newer Knowledge Base export (category tree Contents / ...) that describes features 10.11 does not have (VECTOR, UUID_v7, ...): its help: items are no evidence for 10.11."]
    else:
        notes[3] += " The source tree has the HELP data only from 8.0 on (5.x: a placeholder file), and dev.mysql.com refuses automated requests."
    return {
        "engine": engine,
        "version": version,
        "generated_at": dt.date.today().isoformat(),
        "sources": [
            {"kind": "grammar", "repository": repo, "commit": commit,
             "files": parsers + [MYSQL_KEYWORDS] + [f for f, _t in func_tables] + ([hint_source] if hint_source else [])},
            {"kind": "server", "files": ["mysql.help_category", "mysql.help_topic", "SHOW PRIVILEGES"]
             + (["information_schema.PLUGINS"] if maria else [])},
        ],
        "notes": notes,
        "items": list(unique.values()),
    }


POSTGRES_REPO = "postgres/postgres"
POSTGRES_PARSERS = {
    "sql": ("src/backend/parser/gram.y", ["src/include/parser/kwlist.h"]),
    "plpgsql": ("src/pl/plpgsql/src/pl_gram.y", ["src/pl/plpgsql/src/pl_reserved_kwlist.h",
                                                  "src/pl/plpgsql/src/pl_unreserved_kwlist.h"]),
}
# built-in functions / types of pg_catalog, without I/O and planner support functions (internal arguments)
POSTGRES_FUNCTIONS_SQL = """
SELECT DISTINCT p.proname, p.prokind FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'pg_catalog' AND p.prorettype NOT IN ('internal'::regtype, 'cstring'::regtype)
  AND NOT 'internal'::regtype = ANY (p.proargtypes) AND NOT 'cstring'::regtype = ANY (p.proargtypes)
  AND p.prorettype <> 'trigger'::regtype AND p.prorettype <> 'event_trigger'::regtype
ORDER BY 1"""
POSTGRES_OPERATORS_SQL = "SELECT DISTINCT oprname FROM pg_operator ORDER BY 1"
# option names checked with strcmp(opt->defname, "...") in the C code (the grammar takes <name> <value> lists)
POSTGRES_OPTION_SOURCES = [
    ("EXPLAIN", "src/backend/commands/explain.c"), ("EXPLAIN", "src/backend/commands/explain_state.c"),
    ("VACUUM / ANALYZE", "src/backend/commands/vacuum.c"), ("COPY", "src/backend/commands/copy.c"),
    ("CREATE / ALTER DATABASE", "src/backend/commands/dbcommands.c"), ("REINDEX", "src/backend/commands/indexcmds.c"),
    ("CLUSTER", "src/backend/commands/cluster.c"),
]
POSTGRES_RELOPTIONS = "src/backend/access/common/reloptions.c"
POSTGRES_SERIALS = "src/backend/parser/parse_utilcmd.c"
POSTGRES_TYPES_SQL = """
SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
WHERE n.nspname = 'pg_catalog' AND t.typtype IN ('b', 'r', 'm', 'd', 'e', 'p') AND t.typname NOT LIKE '\\_%'
ORDER BY 1"""


def parse_pg_kwlist(text: str) -> dict[str, str]:
    """TOKEN -> KEYWORD from PG_KEYWORD("abort", ABORT_P, UNRESERVED_KEYWORD, BARE_LABEL) / PG_KEYWORD("all", K_ALL)."""
    return {m.group(2): m.group(1).upper() for m in re.finditer(r'PG_KEYWORD\(\s*"([a-z_0-9]+)"\s*,\s*([A-Z0-9_]+)', text)}


def pg_keyword_words(text: str) -> set[str]:
    """Every keyword; parse_pg_kwlist() keeps one word of a token (elseif and elsif are both K_ELSIF)."""
    return {m.group(1).upper() for m in re.finditer(r'PG_KEYWORD\(\s*"([a-z_0-9]+)"', text)}


def sgml_statement_items(sources: dict[str, str], major: str) -> list[dict]:
    """<refname> of the SQL command reference pages (doc/src/sgml/ref/*.sgml): names and links only."""
    items = []
    for path, text in sorted(sources.items()):
        if "SQL - Language Statements" not in text:
            continue
        rid = re.search(r'<refentry\s+id="([^"]+)"', text)
        url = f"https://www.postgresql.org/docs/{major}/{rid.group(1)}.html" if rid else None
        for name in re.findall(r"<refname>\s*(.*?)\s*</refname>", text, re.S):
            items.append({"id": f"docs:SQL Commands: {' '.join(name.split())}", "kind": "docs", **({"url": url} if url else {})})
    return items


def postgres_option_items(repo: str, commit: str) -> tuple[list[dict], list[str]]:
    items, used = [], []
    for command, path in POSTGRES_OPTION_SOURCES:
        try:
            text = fetch(repo, commit, path)
        except Exception:  # noqa: BLE001 - explain_state.c exists since 18
            continue
        used.append(path)
        for name in sorted(set(re.findall(r'strcmp\(\s*(?:opt|defel)->defname\s*,\s*"(\w+)"\s*\)', text))):
            items.append({"id": f"opt:{command}: {name.upper()}", "kind": "option"})
    text = fetch(repo, commit, POSTGRES_RELOPTIONS)
    used.append(POSTGRES_RELOPTIONS)
    for name in sorted(set(re.findall(r'\{\s*\{\s*"(\w+)"', text))):  # {{"fillfactor", "...", RELOPT_KIND_HEAP ...
        items.append({"id": f"opt:storage parameter: {name.upper()}", "kind": "option"})
    return items, used


def generate_postgresql(version: str, functions: list[tuple], types: list[tuple], operators: list[tuple] = ()) -> dict:
    major = version.split(".")[0]
    tag = f"REL_{version.replace('.', '_')}"
    commit = resolve_commit(POSTGRES_REPO, tag)
    items, kw_group, files = [], {}, []
    for parser, (gfile, kwfiles) in POSTGRES_PARSERS.items():
        keywords, words, used = {}, set(), []
        for kf in kwfiles:
            try:
                text = fetch(POSTGRES_REPO, commit, kf)
                keywords.update(parse_pg_kwlist(text))
                words |= pg_keyword_words(text)
                used.append(kf)
            except Exception:  # noqa: BLE001 - before 12 the PL/pgSQL keywords live in pl_scanner.c
                if parser == "plpgsql" and "src/pl/plpgsql/src/pl_scanner.c" not in used:
                    text = fetch(POSTGRES_REPO, commit, "src/pl/plpgsql/src/pl_scanner.c")
                    keywords.update(parse_pg_kwlist(text))
                    words |= pg_keyword_words(text)
                    used.append("src/pl/plpgsql/src/pl_scanner.c")
        files += [gfile] + used
        items += [it for it in grammar_items(parser, fetch(POSTGRES_REPO, commit, gfile), None, keywords)
                  if it["kind"] == "grammar"]
        for word in words:  # an SQL keyword stays an SQL keyword
            kw_group[word] = None if parser == "sql" or kw_group.get(word, "x") is None else "plpgsql"
    kw_items = [{"id": f"kw:{w}", "kind": "keyword", **({"group": g} if g else {})} for w, g in sorted(kw_group.items())]
    kinds = {"f": None, "a": "aggregate", "w": "window", "p": "procedure"}
    funcs = [{"id": f"func:{name.upper()}", "kind": "function"} for name, _k in functions]
    tys = [{"id": f"type:{name.upper()}", "kind": "type"} for (name,) in types]
    # serial / bigserial / smallserial are expanded by parse_utilcmd.c, not types in pg_type
    serials = sorted(set(re.findall(r'"(\w*serial\d*)"', fetch(POSTGRES_REPO, commit, POSTGRES_SERIALS))))
    tys += [{"id": f"type:{name.upper()}", "kind": "type"} for name in serials]
    files.append(POSTGRES_SERIALS)
    opts, opt_files = postgres_option_items(POSTGRES_REPO, commit)
    files += opt_files
    ops = [{"id": f"op:{name}", "kind": "operator"} for (name,) in operators]
    ref = [p for p in _tree(POSTGRES_REPO, commit) if p.startswith("doc/src/sgml/ref/") and p.endswith(".sgml")]
    docs = sgml_statement_items({p: fetch(POSTGRES_REPO, commit, p) for p in ref}, major)
    unique = {}
    for it in kw_items + sorted(items, key=lambda i: i["id"]) + funcs + tys + opts + ops + docs:
        unique.setdefault(it["id"], it)
    del kinds
    return {
        "engine": "postgresql",
        "version": version,
        "generated_at": dt.date.today().isoformat(),
        "sources": [
            {"kind": "grammar", "repository": POSTGRES_REPO, "commit": commit, "files": files},
            {"kind": "docs-index", "repository": POSTGRES_REPO, "commit": commit, "files": ["doc/src/sgml/ref/*.sgml"]},
            {"kind": "server", "files": ["pg_catalog.pg_proc", "pg_catalog.pg_type", "pg_catalog.pg_operator"]},
        ],
        "notes": [
            "Keywords: kwlist.h (SQL) and the PL/pgSQL keyword lists (group plpgsql: words of the procedural language only, not in pg_get_keywords()).",
            "func: items are the pg_catalog functions of the running server without type I/O, planner-support and trigger functions (arguments / result internal, cstring, trigger); type: items are pg_catalog base, range, multirange, domain, enum and pseudo types (no array or catalog row types).",
            "docs: items are the <refname> entries of the SQL command reference (doc/src/sgml/ref, refmiscinfo 'SQL - Language Statements') - names and links only.",
            "Grammar items ending in (name) are words the parser actions compare an identifier with (CREATE ROLE ... SUPERUSER / LOGIN options, ...).",
            "opt: items are option names the C code checks (EXPLAIN / VACUUM / COPY / CREATE DATABASE / REINDEX / CLUSTER option lists, storage parameters from reloptions.c); op: items are the operator names of pg_operator; SERIAL / BIGSERIAL / SMALLSERIAL come from parse_utilcmd.c.",
            "Not inventoried: EXTRACT / date_part field names (datetime.c tables), configuration parameters (pg_settings), system catalog / information_schema views, number literal forms (scan.l), and grammar alternatives without a keyword of their own (CREATE INDEX ON t (a), FROM t) - their parent rules are items.",
            "psql meta-commands and client applications are not inventoried (client side).",
        ],
        "items": list(unique.values()),
    }


SQLITE_REPO = "sqlite/sqlite"
SQLITE_GRAMMAR = "src/parse.y"
SQLITE_KEYWORDS = "tool/mkkeywordhash.c"
SQLITE_DOCS = "https://www.sqlite.org/lang.html"
SQLITE_FUNCTIONS_SQL = "SELECT DISTINCT name FROM pragma_function_list ORDER BY 1"   # 3.30+
SQLITE_PRAGMAS_SQL = "SELECT name FROM pragma_pragma_list ORDER BY 1"                # 3.30+
SQLITE_MODULES_SQL = "SELECT name FROM pragma_module_list ORDER BY 1"                 # 3.30+
SQLITE_COLLATIONS_SQL = "SELECT name FROM pragma_collation_list ORDER BY 1"


def parse_sqlite_keywords(text: str) -> dict[str, str]:
    """TOKEN -> keyword(s) from mkkeywordhash.c: { "ABORT", "TK_ABORT", ... }; several words can share a
    token (LIKE_KW: GLOB | LIKE | REGEXP, JOIN_KW: CROSS | INNER | ...)."""
    out: dict[str, list[str]] = {}
    for word, tok in re.findall(r'\{\s*"(\w+)"\s*,\s*"TK_(\w+)"', text):
        out.setdefault(tok, []).append(word)
    return {tok: "|".join(words) for tok, words in out.items()}


def sqlite_docs_items(html: str) -> list[dict]:
    """Statement / clause pages of the SQL language index (lang.html): names and links only."""
    items = []
    for href, title in re.findall(r"""href=['"]((?:lang_[a-z_]+|pragma|json1|windowfunctions)\.html(?:#[\w-]+)?)['"]>([^<]+)<""", html):
        items.append({"id": f"docs:SQL language: {' '.join(title.split())}", "kind": "docs", "url": f"https://www.sqlite.org/{href}"})
    return items


def generate_sqlite(version: str, functions: list[tuple] | None, pragmas: list[tuple] | None,
                    modules: list[tuple] | None = None, collations: list[tuple] | None = None, build: str = "") -> dict:
    commit = resolve_commit(SQLITE_REPO, f"version-{version}")
    tokens = parse_sqlite_keywords(fetch(SQLITE_REPO, commit, SQLITE_KEYWORDS))
    grammar = fetch(SQLITE_REPO, commit, SQLITE_GRAMMAR)
    items = [it for it in grammar_items("sql", grammar, None, tokens) if it["kind"] == "grammar"]
    words = sorted({w for v in tokens.values() for w in v.split("|")})
    kw_items = [{"id": f"kw:{w}", "kind": "keyword"} for w in words]
    funcs = [{"id": f"func:{name.upper()}", "kind": "function"} for (name,) in (functions or [])]
    prag = [{"id": f"opt:PRAGMA: {name.upper()}", "kind": "option"} for (name,) in (pragmas or [])]
    prag += [{"id": f"opt:COLLATE: {name.upper()}", "kind": "option"} for (name,) in (collations or [])]
    mods = [{"id": f"module:{name.upper()}", "kind": "module"} for (name,) in (modules or [])
            if not name.startswith("pragma_")]  # eponymous pragma_* tables are the PRAGMAs above
    req = urllib.request.Request(SQLITE_DOCS, headers={"User-Agent": "dbspecs-inventory"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed https host
        docs = sqlite_docs_items(resp.read().decode("utf-8", "replace"))
    unique = {}
    for it in kw_items + sorted(items, key=lambda i: i["id"]) + funcs + prag + mods + docs:
        unique.setdefault(it["id"], it)
    notes = [
        "Grammar: the Lemon grammar src/parse.y at the release tag (optional SQLITE_OMIT_* parts included); keywords from tool/mkkeywordhash.c (tokens such as LIKE_KW / JOIN_KW stand for several words). Alternatives inside %ifdef SQLITE_ENABLE_* carry a condition: they exist only in builds with that option (WITHIN GROUP, UPDATE / DELETE ... ORDER BY LIMIT).",
        f"func: / opt: / module: items come from the library build that runs the tests ({build or 'unknown build'}): functions, pragmas and modules depend on compile options and loaded extensions, not only on the version (e.g. SOUNDEX, GEOPOLY_*, FTS5 test functions).",
        "Not inventoried: words the C code compares (STORED / VIRTUAL of generated columns, REINDEX EXPRESSIONS, JOIN_KW combinations), implicit names (rowid, excluded, new / old, sqlite_schema, sqlite_sequence, ...), STRICT type names, PRAGMA values, date modifiers and strftime codes, number literal forms, FTS5 table options / commands / query language, pragmas that pragma_pragma_list omits (debug builds), and grammar alternatives without a keyword of their own.",
        "func: / opt:PRAGMA: / opt:COLLATE: / module: items are read from pragma_function_list / pragma_pragma_list / pragma_collation_list / pragma_module_list (3.30+). Grammar items ending in (name) are words the actions compare a name with (WITHOUT ROWID, STRICT).",
        "docs: items come from the current SQL language index on sqlite.org (names and links only): it describes the newest release, not this version.",
    ]
    if functions is None:
        notes.append("This library is older than 3.30: it has no pragma_function_list / pragma_pragma_list, so functions and pragmas are not inventoried.")
    return {
        "engine": "sqlite",
        "version": version,
        "generated_at": dt.date.today().isoformat(),
        "sources": [
            {"kind": "grammar", "repository": SQLITE_REPO, "commit": commit, "files": [SQLITE_GRAMMAR, SQLITE_KEYWORDS]},
            {"kind": "docs-index", "files": [SQLITE_DOCS]},
            {"kind": "server", "files": ["pragma_function_list", "pragma_pragma_list", "pragma_module_list", "pragma_collation_list"]},
        ],
        "notes": notes,
        "items": list(unique.values()),
    }


MSDOCS_REPO = "MicrosoftDocs/sql-docs"
MSDOCS_DIRS = ["statements", "functions", "data-types", "database-console-commands", "language-elements", "queries",
               "xml", "spatial-geography", "spatial-geometry"]
MSDOCS_KEYWORDS = "docs/t-sql/language-elements/reserved-keywords-transact-sql.md"
SQLSERVER_OBJECTS_SQL = """
SELECT s.name, o.name, o.type FROM sys.all_objects o JOIN sys.schemas s ON s.schema_id = o.schema_id
WHERE o.is_ms_shipped = 1 AND s.name IN ('sys', 'INFORMATION_SCHEMA')
  AND o.type IN ('U', 'V', 'FN', 'IF', 'TF', 'AF', 'FS', 'FT', 'P', 'X', 'PC')
ORDER BY 1, 2"""


def msdocs_ref(version: str) -> str:
    """The commit of the T-SQL reference for a server version: that of its stored inventory, so that generating it again
    changes only what the server says; the newest one for a new version (or after deleting the inventory)."""
    path = ROOT / "inventory" / "sqlserver" / f"{version}.yaml"
    m = re.search(r"(?m)^  commit: ([0-9a-f]{40})$", path.read_text(encoding="utf-8")) if path.exists() else None
    return m[1] if m else resolve_commit(MSDOCS_REPO, "main")


SQLSERVER_TYPES_SQL = "SELECT name FROM sys.types WHERE is_user_defined = 0 ORDER BY 1"
SQLSERVER_CONFIG_SQL = "SELECT name FROM sys.configurations ORDER BY 1"


def _contents(repo: str, ref: str, path: str) -> list[str]:
    import json
    url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={ref}"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    target = CACHE_DIR / repo.replace("/", "_") / ref / (path + ".listing.json")
    if not target.exists():
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(resp.read())
    return [e["name"] for e in json.loads(target.read_text()) if e["type"] == "file"]


SQLSERVER_YEAR_MAJOR = {"2016": 13, "2017": 14, "2019": 15, "2022": 16, "2025": 17}


def msdocs_sqlserver_floor(text: str) -> int | None:
    """Lowest SQL Server major version a reference page applies to, None = not SQL Server at all.
    monikerRange (>=sql-server-ver16, =sql-server-ver17, >=sql-server-2017) decides; pages without one
    name their products in the applies-to include (sql-asdbmi, sqlserver2022-and-later, fabric-se-dw)."""
    m = re.search(r"(?m)^monikerRange:[ \t]*\"?([^\"\n]*)\"?", text[:4000])
    moniker = m.group(1).strip() if m else ""
    if moniker:
        if "sql-server" not in moniker:
            return None
        vers = [int(v) for v in re.findall(r"sql-server(?:-linux)?-ver(\d+)", moniker)]
        return min(vers) if vers else 0
    inc = re.search(r"includes/applies-to-version/([\w-]+)\.md", text)
    if not inc:
        return 0
    tokens = inc.group(1).split("-")
    if not any(t.startswith("sql") for t in tokens):
        return None
    years = [SQLSERVER_YEAR_MAJOR.get(y) for t in tokens for y in re.findall(r"sqlserver(\d{4})", t)]
    return max([y for y in years if y and y > 14] or [0])


def msdocs_items(ref: str, major: int) -> list[dict]:
    """T-SQL reference pages by file name (alter-table-transact-sql.md -> ALTER TABLE): names and links only.
    Pages that do not apply to SQL Server, or only to newer versions than `major`, are left out."""
    import concurrent.futures as cf
    pages = [(d, n) for d in MSDOCS_DIRS for n in sorted(_contents(MSDOCS_REPO, ref, f"docs/t-sql/{d}"))
             if n.endswith(".md") and n not in ("index.md", "toc.md")]
    with cf.ThreadPoolExecutor(16) as ex:
        texts = list(ex.map(lambda dn: fetch(MSDOCS_REPO, ref, f"docs/t-sql/{dn[0]}/{dn[1]}"), pages))
    items = []
    for (d, name), text in zip(pages, texts):
        floor = msdocs_sqlserver_floor(text)
        if floor is None or floor > major:
            continue
        stem = name[:-3]
        title = re.sub(r"-transact-sql$", "", stem).replace("-", " ").upper()
        items.append({"id": f"docs:{d}: {title}", "kind": "docs",
                      "url": f"https://learn.microsoft.com/sql/t-sql/{d}/{stem}"})
    return items


def msdocs_function_candidates(ref: str) -> list[str]:
    """Function names to probe on the server, from the functions/*.md file names (db-id -> DB_ID)."""
    out = []
    for name in _contents(MSDOCS_REPO, ref, "docs/t-sql/functions"):
        if name.endswith(".md"):
            stem = re.sub(r"-transact-sql$", "", name[:-3])
            out.append(stem.replace("-", "_").upper())
    return sorted(set(out))


def msdocs_keywords(text: str) -> list[str]:
    """Reserved keywords of SQL Server: the first :::row::: table of the page (ODBC / future keywords follow)."""
    head = re.split(r"\n## ", text.split(":::row:::", 1)[1] if ":::row:::" in text else "", maxsplit=1)[0]
    return sorted({w for w in re.findall(r":::column:::\s*([A-Z_][A-Z0-9_]*)\s*:::column-end:::", head)})


SQLSERVER_LISTS = {
    "USE HINT": "SELECT name FROM sys.dm_exec_valid_use_hints",
    "database scoped configuration": "SELECT name FROM sys.database_scoped_configurations",
    "AT TIME ZONE": "SELECT name FROM sys.time_zone_info",
    "SET LANGUAGE": "SELECT name FROM sys.syslanguages",
}


def probe_sqlserver_functions(cur, names: list[str]) -> list[str]:
    """Names that are built-in functions on this server: SELECT f() fails with 195 (not a recognized
    built-in function name) only when f does not exist; @@x and table-valued forms are tried too."""
    found = []
    for name in names:
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
            continue
        for sql, label in ((f"SELECT {name}()", name), (f"SELECT @@{name}", f"@@{name}"),
                           (f"SELECT * FROM {name}()", name)):
            try:
                cur.execute(sql)
                cur.fetchall()
                found.append(label)
                break
            except Exception as e:  # noqa: BLE001 - the error number tells missing from present
                msg = str(e)
                if label.startswith("@@") and ("Must declare" in msg or "137" in msg or "Incorrect syntax" in msg):
                    continue
                if "is not a recognized" in msg or "(195" in msg or "Invalid object name" in msg or "(208" in msg \
                        or "(4121" in msg or "Incorrect syntax" in msg:
                    continue
                found.append(label)
                break
    return sorted(set(found))


def generate_sqlserver(version: str, objects: list[tuple], types: list[tuple], configs: list[tuple],
                       functions: list[str] = (), lists: dict[str, list[tuple]] | None = None) -> dict:
    ref = msdocs_ref(version)
    major = int(version.split(".")[0])
    kw_items = [{"id": f"kw:{w}", "kind": "keyword"} for w in msdocs_keywords(fetch(MSDOCS_REPO, ref, MSDOCS_KEYWORDS))]
    kinds = {"U": "table", "V": "view", "FN": "function", "IF": "function", "TF": "function", "AF": "function", "FS": "function",
             "FT": "function", "P": "procedure", "X": "procedure", "PC": "procedure"}
    objs = [{"id": f"object:{kinds[t.strip()]}: {schema}.{name}", "kind": "object"} for schema, name, t in objects]
    tys = [{"id": f"type:{name.upper()}", "kind": "type"} for (name,) in types]
    opts = [{"id": f"opt:sp_configure: {name}", "kind": "option"} for (name,) in configs]
    for label, rows in (lists or {}).items():
        opts += [{"id": f"opt:{label}: {row[0]}", "kind": "option"} for row in rows]
    funcs = [{"id": f"func:{name}", "kind": "function"} for name in functions]
    docs = msdocs_items(ref, major)
    unique = {}
    for it in kw_items + funcs + tys + opts + objs + docs:
        unique.setdefault(it["id"], it)
    return {
        "engine": "sqlserver",
        "version": version,
        "generated_at": dt.date.today().isoformat(),
        "sources": [
            {"kind": "docs-index", "repository": MSDOCS_REPO, "commit": ref,
             "files": [f"docs/t-sql/{d}/*.md" for d in MSDOCS_DIRS] + [MSDOCS_KEYWORDS]},
            {"kind": "server", "files": ["sys.all_objects", "sys.types", "sys.configurations"]},
        ],
        "notes": [
            "SQL Server publishes no grammar: there are no grammar items. The statement / function index comes from the file names of the T-SQL reference (MicrosoftDocs/sql-docs, CC BY 4.0) at the current docs commit; pages whose monikerRange / applies-to names no SQL Server (Azure Synapse, Fabric, Azure SQL only) or only newer versions are left out. The docs floor is 2017, so docs: items of 2017-era features are not version-exact.",
            "func: items are the function names of the reference (file names, db-id -> DB_ID) that this server accepts: SELECT f() / SELECT @@f / SELECT * FROM f() is probed, error 195 / 208 means the function does not exist. Rowset functions that need arguments before they parse (OPENJSON, OPENXML, CONTAINSTABLE, ...) are not found this way.",
            "opt: items also list USE HINT names, database scoped configurations, AT TIME ZONE names and SET LANGUAGE names of the server; collations (fn_helpcollations, thousands of names) are not listed.",
            "kw: items are the reserved keywords of the reference page (first table; ODBC and future keywords are not included).",
            "object: items are the system views, functions and procedures shipped in sys / INFORMATION_SCHEMA of the running server (catalog views, DMVs, sp_* procedures); type: items are the system data types; opt:sp_configure: items the server configuration options.",
            "Not inventoried: collation names, data type synonyms (DEC, INTEGER, DOUBLE PRECISION, ROWVERSION, ...) and the variable-only types TABLE / CURSOR, datepart names, CONVERT styles, table / query / join hint names (docs pages only), pseudo-columns ($IDENTITY, $ROWGUID, graph columns), inserted / deleted, CHANGETABLE / CHANGE_TRACKING_* (documented outside docs/t-sql), sqlcmd mode (:r, :setvar, $(var)).",
        ],
        "items": list(unique.values()),
    }


SPHINX_REPO = "sphinxsearch/sphinx"
SPHINX2_PARSERS = {
    "sphinxql": ("src/sphinxql.y", "src/sphinxql.l"),
    "sphinxexpr": ("src/sphinxexpr.y", None),
    "sphinxquery": ("src/sphinxquery.y", None),
    "sphinxselect": ("src/sphinxselect.y", None),
}


def docbook_items(xml: str, base_url: str) -> list[dict]:
    """Section titles of a DocBook manual (Sphinx 2.x doc/sphinx.xml)."""
    items = []
    for m in re.finditer(r'<sect(\d)\s+id="([^"]+)"[^>]*>\s*<title>(.*?)</title>', xml, re.S):
        title = re.sub(r"<[^>]+>", "", m.group(3)).strip()
        items.append({"id": f"docs-page:{m.group(2)}: {' '.join(title.split())}", "kind": "docs",
                      "url": f"{base_url}#{m.group(2)}"})
    return items


def generate_sphinx(version: str, handshake: str, doc_markdown: str | None) -> dict:
    """2.x: grammar at the release commit (open source) + DocBook manual; 3.x: no sources are
    published, only the manual shipped in the binary archive (headings)."""
    items: list[dict] = []
    sources: list[dict] = []
    notes = []
    m = re.search(r"\(([0-9a-f]{7,})\)|commit ([0-9a-f]{7,})", handshake)
    short = (m.group(1) or m.group(2)) if m else None
    if version.startswith("2.") and short:
        commit = resolve_commit(SPHINX_REPO, short)
        keyword_parsers: dict[str, list[str]] = {}
        for parser, (gfile, lfile) in SPHINX2_PARSERS.items():
            g = fetch(SPHINX_REPO, commit, gfile)
            lx = fetch(SPHINX_REPO, commit, lfile) if lfile else None
            for it in grammar_items(parser, g, lx):
                if it["kind"] == "keyword":
                    keyword_parsers.setdefault(it["id"], []).append(parser)
                else:
                    items.append(it)
        items = [{"id": k, "kind": "keyword", "parsers": v} for k, v in sorted(keyword_parsers.items())] \
            + sorted(items, key=lambda i: i["id"])
        items += docbook_items(fetch(SPHINX_REPO, commit, "doc/sphinx.xml"), "https://sphinxsearch.com/docs/sphinx2.html")
        sources = [{"kind": "grammar", "repository": SPHINX_REPO, "commit": commit,
                    "files": [f for pair in SPHINX2_PARSERS.values() for f in pair if f]},
                   {"kind": "docs-index", "repository": SPHINX_REPO, "commit": commit, "files": ["doc/sphinx.xml"]}]
    elif doc_markdown is not None:
        items = page_items(doc_markdown, "sphinx3", "https://sphinxsearch.com/docs/")
        sources = [{"kind": "docs-index", "files": ["doc/sphinx3.md (vendor binary archive)"]}]
        notes.append("Sphinx 3 publishes no parser sources: only the manual's headings are inventoried, so keywords and grammar forms are missing - check them against the server.")
    unique = {}
    for it in items:
        unique.setdefault(it["id"], it)
    return {"engine": "sphinx", "version": version, "generated_at": dt.date.today().isoformat(),
            "sources": sources, "notes": notes, "items": list(unique.values())}


def write(doc: dict) -> Path:
    path = INVENTORY_DIR / doc["engine"] / f"{doc['version']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "# Generated by `uv run dbspecs inventory` from the engine's sources - do not edit.\n"
    path.write_text(header + yaml.safe_dump(doc, sort_keys=False, width=120, allow_unicode=True), encoding="utf-8")
    return path


# --- classification -------------------------------------------------------------------------

def stored() -> dict[str, dict[str, dict]]:
    """engine -> version -> inventory document"""
    out: dict[str, dict[str, dict]] = {}
    for path in sorted(INVENTORY_DIR.glob("*/*.yaml")):
        doc = load_yaml(path)
        out.setdefault(doc["engine"], {})[doc["version"]] = doc
    return out


AUTO_KEYWORDS = {"match": ["kw:*"], "status": "covered", "specs": ["keywords:keyword-list"],
                 "reason": "listed in keywords/<engine>/<version>.yaml"}


@lru_cache(maxsize=None)
def _rule_regex(patterns: tuple[str, ...]):
    """Scope rules are the same for every version of an engine: compile each once."""
    return re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in patterns))


def classify(inventory: dict, scope: dict | None, keyword_doc: dict | None) -> dict[str, dict | None]:
    """item id -> first matching scope rule (None = unclassified). Keywords contained in the
    engine's keyword file are covered without a rule."""
    rules = (scope or {}).get("rules", [])
    known = set((keyword_doc or {}).get("reserved", [])) | set((keyword_doc or {}).get("nonreserved", []))
    # one regex per rule (patterns joined), compiled once: inventories have thousands of items
    compiled = [(_rule_regex(tuple(r["match"])), r) for r in rules]
    out = {}
    for it in inventory["items"]:
        rule = next((r for rx, r in compiled if rx.match(it["id"])), None)
        if rule is None and it["kind"] == "keyword" and it["id"][3:] in known:
            rule = AUTO_KEYWORDS
        out[it["id"]] = rule
    return out


def spec_applies(specs, ref: str, engine: str) -> str | None:
    """None if <kind>:<id> exists and describes the engine, else the problem."""
    kind, _, sid = ref.partition(":")
    if kind == "keywords":
        return None
    if kind == "functions":
        from .functions import stored_lists
        return None if sid == engine and sid in stored_lists(specs) else f"no function list for {engine}"
    if kind == "objects":
        from .objects import stored_lists as object_lists
        return None if sid == engine and sid in object_lists(specs) else f"no object list for {engine}"
    if sid not in specs.docs.get(kind, {}):
        return f"unknown {kind} '{sid}'"
    doc = specs.get(kind, sid)
    present = {
        "syntax": lambda d: engine in d["grammars"] or engine in d.get("not_applicable", {}),
        "capability": lambda d: engine in d["support"],
        "operation": lambda d: engine in d["implementations"],
        "query": lambda d: any(v["engine"] == engine for v in d["variants"]) or engine in d.get("not_applicable", {}),
        "lexical": lambda d: specs.get("engine", engine)["lexical"] == sid,
        "engine": lambda d: sid == engine,
        "types": lambda d: sid == engine,
        "functions": lambda d: sid == engine,
    }[kind]
    return None if present(doc) else f"{kind} '{sid}' says nothing about {engine}"
