"""Loading spec files, version ranges, templates."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]

# directory -> schema file; every *.yaml below the directory is validated against it
KINDS = {
    "engines": "engine",
    "protocols": "protocol",
    "lexical": "lexical",
    "capabilities": "capability",
    "operations": "operation",
    "queries": "query",
    "syntax": "syntax",
    "keywords": "keywords",
    "types": "types",
    "type-lists": "typelist",
    "functions": "functions",
    "function-lists": "functionlist",
    "object-lists": "objectlist",
    "error-lists": "errorlist",
    "inventory": "inventory",
    "scope": "scope",
    "tests/cases": "test",
    "tests/split": "split",
    "tests/highlight": "highlight",
    "tests/completion": "completion",
    "tests/diagnostics": "diagnostics-test",
    "tests/name-roles": "name-roles-test",
    "errors": "errors",
    "tests/errors": "errors-test",
    "tests/error-classes": "error-classes-test",
    "statements": "statements",
    "tests/statements": "statements-test",
    "context": "context",
}


class _Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """SafeLoader (libyaml when available: the inventories are large) that keeps dates as strings
    (JSON has no date type)."""


_Loader.yaml_implicit_resolvers = {
    ch: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for ch, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


YAML_CACHE = ROOT / "dist" / ".cache" / "yaml"
_CACHE_FORMAT = 1  # bump when _Loader changes what a document parses to


def _parse_yaml(path: Path):
    with path.open(encoding="utf-8") as fh:
        return yaml.load(fh, Loader=_Loader)


def load_yaml(path: Path):
    """Parse a YAML file, through a per-file cache of the parsed document in dist/.cache/yaml/: building
    the Python objects is what costs (the generated lists make up most of the ~900 files), unpickling is
    much cheaper. An entry is reused only while the file's size and mtime are unchanged. DBSPECS_NO_CACHE=1
    turns the cache off."""
    import hashlib
    import os
    import pickle

    if os.environ.get("DBSPECS_NO_CACHE"):
        return _parse_yaml(path)
    path = Path(path).resolve()
    st = path.stat()
    key = (_CACHE_FORMAT, str(path), st.st_size, st.st_mtime_ns)
    entry = YAML_CACHE / (hashlib.sha256(str(path).encode()).hexdigest() + ".pickle")
    try:
        with entry.open("rb") as fh:
            cached_key, doc = pickle.load(fh)
        if cached_key == key:
            return doc
    except (OSError, EOFError, pickle.UnpicklingError, ValueError, TypeError, AttributeError):
        pass  # missing, stale format or half-written by a crashed run: parse again
    doc = _parse_yaml(path)
    try:
        YAML_CACHE.mkdir(parents=True, exist_ok=True)
        tmp = entry.with_name(f"{entry.name}.{os.getpid()}.tmp")
        with tmp.open("wb") as fh:
            pickle.dump((key, doc), fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, entry)  # atomic: parallel workers never read a partial entry
    except OSError:
        pass  # read-only checkout: work without the cache
    return doc


@dataclass
class Specs:
    root: Path
    docs: dict[str, dict[str, dict]] = field(default_factory=dict)  # kind -> id -> doc
    paths: dict[tuple[str, str], Path] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path = ROOT) -> "Specs":
        specs = cls(root)
        for directory, kind in KINDS.items():
            specs.docs[kind] = {}
            for path in sorted((root / directory).rglob("*.yaml")):
                doc = load_yaml(path)
                doc_id = doc.get("id") if isinstance(doc, dict) else None
                specs.docs[kind][doc_id or str(path)] = doc
                specs.paths[(kind, doc_id or str(path))] = path
        return specs

    def get(self, kind: str, doc_id: str) -> dict:
        return self.docs[kind][doc_id]

    def path(self, kind: str, doc_id: str) -> Path:
        return self.paths[(kind, doc_id)]


# --- versions ---------------------------------------------------------------

@lru_cache(maxsize=None)
def parse_version(text: str) -> tuple[int, ...]:
    m = re.match(r"^\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text))
    if not m:
        raise ValueError(f"not a version: {text!r}")
    return tuple(int(p) if p is not None else 0 for p in m.groups())


def in_range(version: str | tuple, entry: dict) -> bool:
    """since inclusive, until exclusive."""
    v = parse_version(version) if isinstance(version, str) else version
    if "since" in entry and v < parse_version(entry["since"]):
        return False
    if "until" in entry and v >= parse_version(entry["until"]):
        return False
    return True


def statement_for(statements: list[dict], version: str) -> dict | None:
    """Pick the versioned statement that applies (last match wins)."""
    found = None
    for st in statements:
        if in_range(version, st):
            found = st
    return found


def variant_for(query: dict, engine: str, version: str) -> dict | None:
    found = None
    for var in query["variants"]:
        if var["engine"] == engine and in_range(version, var):
            found = var
    return found


# --- templates --------------------------------------------------------------

_SECTION = re.compile(r"\{\{([#^])(\w+)\}\}(.*?)\{\{/\2\}\}", re.S)
_VAR = re.compile(r"\{\{(\w+)\}\}")


def render(template: str, params: dict) -> str:
    """Mustache subset: {{name}}, {{#name}}...{{/name}} (if set), {{^name}}...{{/name}} (if not set)."""

    def section(m):
        v = params.get(m.group(2))
        is_set = not (v is None or v is False or v == "")
        return m.group(3) if is_set == (m.group(1) == "#") else ""

    out = _SECTION.sub(section, template)

    def var(m):
        name = m.group(1)
        if name not in params or params[name] is None:
            raise KeyError(f"template parameter missing: {name}")
        return str(params[name])

    return _VAR.sub(var, out)


class QuoteError(ValueError):
    """A value the dialect cannot quote (README, "Queries and templates")."""


def _quote_ok(q: dict, version, settings: dict | None) -> bool:
    from .lexer import applies

    v = parse_version(version) if isinstance(version, str) else version
    return applies(q, v, settings or {}) and not any(k in q for k in ("prefix", "prefix_pattern", "tag"))


def quote_identifier(lexical: dict, name: str, version="0", settings: dict | None = None) -> str:
    """Quote with the dialect's preferred identifier quote (README, "Queries and templates")."""
    from .lexer import active_escapes

    pref = lexical["identifiers"].get("preferred_quote")
    for q in lexical["identifiers"]["quotes"]:
        if q["open"] == pref and _quote_ok(q, version, settings):
            close = q["close"]
            if close in name:
                if "double" not in active_escapes(q, settings or {}):
                    raise QuoteError(f"{lexical['id']}: {close!r} cannot be written in a quoted identifier")
                name = name.replace(close, close + close)
            return f"{q['open']}{name}{close}"
    raise QuoteError(f"no applicable preferred identifier quote in lexical spec {lexical['id']}")


def quote_literal(lexical: dict, value: str, version="0", settings: dict | None = None) -> str:
    """Quote a string literal with the dialect's plain single-quote rule (README, "Queries and templates")."""
    from .lexer import active_escapes

    for q in lexical["strings"]:
        if q.get("kind") == "string" and q["open"] == "'" and _quote_ok(q, version, settings):
            esc = active_escapes(q, settings or {})
            if "backslash" in esc:
                value = value.replace("\\", "\\\\")
            if "double" in esc:
                value = value.replace("'", "''")
            elif "backslash" in esc:
                value = value.replace("'", "\\'")
            elif "'" in value:
                raise QuoteError(f"{lexical['id']}: ' cannot be written in a string literal")
            return f"'{value}'"
    raise QuoteError(f"no applicable plain string literal rule in lexical spec {lexical['id']}")


def quote_value(lexical: dict, kind: str, value, version="0", settings: dict | None = None):
    """A template parameter's value, quoted per its kind."""
    if kind == "identifier":
        return quote_identifier(lexical, str(value), version, settings)
    if kind == "qualified-identifier":
        return ".".join(quote_identifier(lexical, part, version, settings) for part in str(value).split("."))
    if kind == "string-literal":
        return quote_literal(lexical, str(value), version, settings)
    return value


_INTEGER = re.compile(r"[+-]?[0-9]+")


def implementation_for(op: dict, engine: str, version: str) -> dict | None:
    """The operation's implementation for a server: the last one of the engine whose range contains the version,
    None if there is none or its status is unsupported / unknown (README, "Queries and templates")."""
    impl = statement_for(op["implementations"].get(engine, []), version)
    if impl is None or impl["status"] in ("unsupported", "unknown"):
        return None
    return impl


def operation_sql(op: dict, impl: dict, lexical: dict, params: dict, version="0",
                  settings: dict | None = None) -> list[str]:
    """Render an operation implementation into its statements (README, "Queries and templates").

    Values are text (or bool / int as YAML gives them); a boolean is true or false. A parameter is set if it is
    present, not null, not empty and not false. Raises KeyError for a missing, required or unknown parameter,
    ValueError (QuoteError) for a value its kind cannot take."""
    if impl.get("method") == "protocol":
        raise ValueError(f"operation {op['id']} is a protocol call ({impl.get('protocol_call', '?')}), not SQL")
    kinds = {p["name"]: p["kind"] for p in op["parameters"]}
    values: dict = {}  # the parameters that are set, quoted per their kind
    for name, value in params.items():
        if name not in kinds:
            raise KeyError(f"operation {op['id']} has no parameter {name}")
        kind = kinds[name]
        if kind == "boolean":
            if not (value is None or isinstance(value, bool) or value in ("true", "false")):
                raise ValueError(f"parameter {name}: a boolean is true or false, not {value!r}")
            if value is True or value == "true":
                values[name] = True
        elif value is None or value == "":
            continue
        elif kind == "integer":
            text = str(value)
            if isinstance(value, bool) or not _INTEGER.fullmatch(text):
                raise ValueError(f"parameter {name}: not an integer: {value!r}")
            values[name] = text
        else:
            values[name] = quote_value(lexical, kind, str(value), version, settings)
    for name in impl.get("requires", []):
        if name not in values:
            raise KeyError(f"template parameter missing: {name}")
    statements = [render(t, values) for t in impl.get("steps") or [impl["template"]]]
    return [s for s in statements if s.strip()]


def query_sql(var: dict, sql: str, lexical: dict, params: dict, version="0",
              settings: dict | None = None) -> tuple[str, dict]:
    """Substitute a variant's inline_parameters (quoted) into the SQL; returns (sql, remaining params)."""
    inline = var.get("inline_parameters", {})
    if not inline:
        return sql, params
    values = {name: quote_value(lexical, kind, params[name], version, settings) for name, kind in inline.items()}
    return render(sql, values), {k: v for k, v in params.items() if k not in inline}


_PLACEHOLDER = re.compile(r"(?<![:A-Za-z0-9_]):([A-Za-z_][A-Za-z0-9_]*)")
_OPAQUE = ("comment", "string", "identifier")


def placeholders(lexer, sql: str) -> list[tuple[int, int, str]]:
    """The :name placeholders outside quotes and comments: (start, end, name), character offsets."""
    masked = list(sql)
    for t in lexer.tokens(sql):
        if t.kind in _OPAQUE:
            masked[t.start:t.end] = " " * (t.end - t.start)
    return [(m.start(), m.end(), m.group(1)) for m in _PLACEHOLDER.finditer("".join(masked))]


def translate_placeholders(lexer, sql: str, style) -> str:
    """Replace each placeholder with style(name, index) (index: 0-based occurrence)."""
    out, pos = [], 0
    for i, (start, end, name) in enumerate(placeholders(lexer, sql)):
        out += [sql[pos:start], style(name, i)]
        pos = end
    return "".join(out) + sql[pos:]


def _as_text(v):
    if isinstance(v, (bytes, bytearray)):
        return v.decode()
    if isinstance(v, bool):
        return str(int(v))
    return v if v is None or isinstance(v, str) else str(v)


def _typed(v, ctype: str | None, name: str):
    if v is None or ctype != "integer" or isinstance(v, int):
        return v
    if not re.fullmatch(r"[+-]?[0-9]+", str(v)):
        raise ValueError(f"{name}: {v!r} is not a decimal integer")
    return int(v)


def apply_transform(var: dict, raw_rows: list[dict], params: dict, columns: list[dict] | None = None) -> list[dict]:
    """Contract rows from engine-native rows per the variant's transform (README, "Queries and templates").
    Raw values are read as text (what a client gets from the wire); columns: the contract's, for the types."""
    rules = var.get("transform")
    if not rules:
        return raw_rows
    pivot = var.get("pivot")
    if pivot:
        raw_rows = _pivot(raw_rows, pivot)
    types = {c["name"]: c["type"] for c in columns or []}
    out = []
    for n, raw in enumerate(raw_rows, 1):
        row = {}
        for name, rule in rules.items():
            if "column" in rule:
                if rule["column"] not in raw and pivot:
                    raw = {**raw, rule["column"]: None}  # pivot: a name the engine does not report reads as NULL
                if rule["column"] not in raw:
                    raise KeyError(f"{name}: raw row has no column {rule['column']!r}")
                v = _as_text(raw[rule["column"]])
                if "null_if" in rule and v == rule["null_if"]:
                    v = None
                if "map" in rule:
                    if v not in rule["map"]:
                        raise ValueError(f"{name}: raw value {v!r} of {rule['column']} not in map")
                    v = rule["map"][v]
                elif "equals" in rule:
                    v = v is not None and v == rule["equals"]
                elif "contains" in rule:
                    v = rule["contains"] in split_words(v or "")
                elif rule.get("empty_as_null") and v == "":
                    v = None
                v = _typed(v, types.get(name), name)
            elif "param" in rule:
                v = params[rule["param"]]
            elif "const" in rule:
                v = rule["const"]
            else:
                v = n
            row[name] = v
        for extra in var.get("extra_columns", []):
            if extra["column"] not in raw and not pivot:
                raise KeyError(f"{extra['name']}: raw row has no column {extra['column']!r}")
            row[extra["name"]] = _as_text(raw.get(extra["column"]))
        out.append(row)
    return out


def _pivot(raw_rows: list[dict], pivot: dict) -> list[dict]:
    """Name / value rows (SHOW ... STATUS) folded into one raw row: the `name` column's value of each row becomes a
    column holding its `value` column's value (names compared exactly, values as they are). No raw rows: no row. A name
    twice or a NULL name is an error."""
    if not raw_rows:
        return []
    row = {}
    for raw in raw_rows:
        for col in (pivot["name"], pivot["value"]):
            if col not in raw:
                raise KeyError(f"pivot: raw row has no column {col!r}")
        key = _as_text(raw[pivot["name"]])
        if key is None:
            raise ValueError(f"pivot: NULL in the name column {pivot['name']!r}")
        if key in row:
            raise ValueError(f"pivot: name {key!r} twice")
        row[key] = raw[pivot["value"]]
    return [row]


def split_words(text: str) -> list[str]:
    """Split at runs of Unicode White_Space (lexer.is_space)."""
    from .lexer import is_space

    words, cur = [], []
    for ch in text:
        if is_space(ch):
            if cur:
                words.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        words.append("".join(cur))
    return words
