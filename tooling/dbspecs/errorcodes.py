"""Error catalogue (README, "Server errors"): every error code of a server version with its symbolic name, and the class
a client acts on.

`dbspecs error-codes` writes error-lists/<engine>/<version>.yaml from the engine's own sources at the build commit of
the inventoried version (MySQL / MariaDB: the comp_err message files and the client library's errmsg.h; PostgreSQL:
errcodes.txt; SQLite: sqlite.h.in; Manticore / Sphinx 2: the MySQL error enum of searchd) and, for SQL Server, from
sys.messages of the running server. The classes are curated in errors/<engine>.yaml (`classes`); `classify` is the
reference lookup. Message texts are never copied: only numbers, names, SQLSTATEs and severities.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.request
from pathlib import Path

import yaml

from .specs import ROOT, Specs, in_range, load_yaml, parse_version

LIST_DIR = ROOT / "error-lists"
CLASSES = ("connection-lost", "deadlock", "serialization", "lock-timeout", "timeout", "canceled", "duplicate-key",
           "foreign-key", "not-null", "check", "invalid-data", "permission", "authentication", "syntax",
           "unknown-object", "already-exists", "read-only", "out-of-resources", "other")
RETRY = ("statement", "transaction")
SOURCE_ENGINES = ("mysql", "mariadb", "postgresql", "sqlite", "manticore", "sphinx")
SERVER_ENGINES = ("sqlserver",)
MARIADB_CLIENT_REPO = "MariaDB/mariadb-connector-c"


# --- sources ---------------------------------------------------------------------------------------------------------

def parse_comp_err(text: str) -> list[dict]:
    """The message file of comp_err (MySQL share/messages_to_clients.txt, sql/share/errmsg-utf8.txt; MariaDB
    sql/share/errmsg-utf8.txt): a name line opens the next number, `start-error-number` / `skip-to-error-number` set
    the counter, `reserved-error-section` only reserves. Entries a version no longer sends (MySQL OBSOLETE_*, MariaDB
    ER_UNUSED_*) are left out."""
    out, number = [], None
    for line in text.splitlines():
        if not line or line[0] in " \t#":
            continue
        words = line.split()
        if words[0] in ("start-error-number", "skip-to-error-number"):
            number = int(words[1])
            continue
        if words[0] in ("languages", "default-language", "reserved-error-section") or number is None:
            continue
        m = re.match(r"^([A-Za-z][A-Za-z0-9_]*),?$", words[0])  # comp_err takes a trailing comma (MySQL 5.7, 3109)
        if not m:
            raise ValueError(f"comp_err message file: cannot read the line {line!r}")
        name = m.group(1)
        if not (name.startswith("OBSOLETE_") or re.match(r"^(ER|WARN)_UNUSED", name)):
            entry = {"code": number, "name": name}
            if len(words) > 1 and re.match(r"^[0-9A-Z]{5}$", words[1]):
                entry["sqlstate"] = words[1]
            out.append(entry)
        number += 1
    return out


CLIENT_BOUNDS = {"CR_MIN_ERROR", "CR_MAX_ERROR", "CR_ERROR_FIRST", "CR_ERROR_LAST", "CER_MIN_ERROR", "CER_MAX_ERROR",
                 "CR_MYSQL_LAST_ERROR", "CER_MYSQL_LAST_ERROR", "CR_MARIADB_LAST_ERROR", "CER_MARIADB_LAST_ERROR"}


def parse_client_errmsg(text: str) -> list[dict]:
    """`#define CR_<NAME> <number>` (and Connector/C's CER_<NAME>) of the client library's errmsg.h."""
    out = []
    for name, num in re.findall(r"^#define[ \t]+(C(?:E)?R_[A-Z0-9_]+)[ \t]+([0-9]+)\b", text, re.M):
        if name not in CLIENT_BOUNDS and not name.endswith("_LAST_ERROR"):
            out.append({"code": int(num), "name": name, "kind": "client"})
    return out


def parse_errcodes(text: str) -> tuple[list[dict], dict[str, str]]:
    """PostgreSQL src/backend/utils/errcodes.txt: SQLSTATE, E / W / S, macro, condition name (the PL/pgSQL name)."""
    out, classes = [], {}
    for line in text.splitlines():
        m = re.match(r"^Section: Class ([0-9A-Z]{2}) - (.*)$", line)
        if m:
            classes[m.group(1)] = m.group(2).strip()
            continue
        m = re.match(r"^([0-9A-Z]{5})\s+([EWS])\s+(ERRCODE_[A-Z0-9_]+)(?:\s+([a-z0-9_]+))?\s*$", line)
        if m:
            entry = {"code": m.group(1), "name": m.group(4) or m.group(3).removeprefix("ERRCODE_").lower()}
            if m.group(2) != "E":
                entry["kind"] = {"W": "warning", "S": "success"}[m.group(2)]
            out.append(entry)
    return out, classes


SQLITE_SUCCESS = {"SQLITE_OK", "SQLITE_ROW", "SQLITE_DONE", "SQLITE_OK_LOAD_PERMANENTLY", "SQLITE_OK_SYMLINK"}
SQLITE_LOG_ONLY = {"SQLITE_NOTICE", "SQLITE_WARNING"}


def parse_sqlite_codes(text: str) -> list[dict]:
    """The result codes of sqlite.h.in: primary codes `#define SQLITE_X n /* ... */` between SQLITE_OK and SQLITE_DONE,
    extended codes `#define SQLITE_X_Y (SQLITE_X | (n<<8))`."""
    start = text.index("#define SQLITE_OK ")
    end = text.index("#define SQLITE_OPEN_READONLY")
    primary, out = {}, []
    for name, num in re.findall(r"^#define (SQLITE_[A-Z_]+)\s+([0-9]+)\b", text[start:end], re.M):
        primary[name] = int(num)
        out.append({"code": int(num), "name": name})
    for name, base, shift in re.findall(r"^#define (SQLITE_[A-Z0-9_]+)\s+\((SQLITE_[A-Z_]+)\s*\|\s*\(([0-9]+)<<8\)\)",
                                        text[start:end], re.M):
        if base in primary:
            out.append({"code": primary[base] | (int(shift) << 8), "name": name})
    for e in out:
        if e["name"] in SQLITE_SUCCESS or e["name"] in SQLITE_LOG_ONLY or e["name"].split("_")[0:2] == ["SQLITE", "NOTICE"] \
                or e["name"].startswith(("SQLITE_NOTICE_", "SQLITE_WARNING_", "SQLITE_OK_")):
            e["kind"] = "success" if e["name"] in SQLITE_SUCCESS or e["name"].startswith("SQLITE_OK") else "warning"
    return sorted(out, key=lambda e: e["code"])


def parse_search_enum(text: str) -> list[dict]:
    """searchd's MySQL error codes: `enum class EMYSQL_ERR { NAME = n, ... }` (Manticore) or
    `enum MysqlErrors_e { MYSQL_ERR_NAME = n, ... }` (Sphinx 2, early Manticore)."""
    m = re.search(r"enum(?:\s+class)?\s+(?:EMYSQL_ERR|MysqlErrors_e)\b[^{]*\{(.*?)\}", text, re.S)
    if not m:
        return []
    return [{"code": int(num), "name": name.removeprefix("MYSQL_ERR_")}
            for name, num in re.findall(r"\b([A-Z][A-Z0-9_]*)\s*=\s*([0-9]+)", m.group(1))]


def _inventory_commit(engine: str, version: str) -> tuple[str, str]:
    inv = load_yaml(ROOT / "inventory" / engine / f"{version}.yaml")
    src = next(s for s in inv["sources"] if s.get("commit") and s.get("repository"))
    return src["repository"], src["commit"]


def _submodule(repo: str, commit: str, path: str) -> str:
    """The commit of a submodule at a commit (cached under dist/cache: the GitHub API is rate-limited)."""
    from .inventory import CACHE_DIR
    cache = CACHE_DIR / repo.replace("/", "_") / commit / f"{path}.submodule"
    if not cache.exists():
        url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={commit}"
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed https host
            sha = json.load(resp)["sha"]
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(sha, encoding="utf-8")
    return cache.read_text(encoding="utf-8").strip()


def _first(repo: str, commit: str, paths: list[str]) -> tuple[str, str]:
    from .inventory import fetch
    for p in paths:
        try:
            return p, fetch(repo, commit, p)
        except Exception:  # noqa: BLE001 - the file moved between versions
            continue
    raise FileNotFoundError(f"{repo}@{commit}: none of {paths}")


NOTES = {
    "mysql": ["Server errors from the comp_err message file (share/messages_to_clients.txt since 8.0, before "
              "sql/share/errmsg-utf8.txt) with the SQLSTATE given there; OBSOLETE_* entries are left out. The server's "
              "error-log codes (MY-01xxxx) are never sent to clients and are not listed. kind client: the C client "
              "library's codes (include/errmsg.h, 2000-2999) that libmysqlclient and drivers modelled on it report "
              "for errors the client detects (lost connection, server gone)."],
    "mariadb": ["Server errors from sql/share/errmsg-utf8.txt with the SQLSTATE given there; ER_UNUSED_* entries are "
                "left out. kind client: the codes of MariaDB Connector/C (include/errmsg.h of the libmariadb submodule "
                "at the build commit: CR_* 2000-2999 and 5000-5999) that the client library reports for errors it "
                "detects."],
    "postgresql": ["Every SQLSTATE of src/backend/utils/errcodes.txt with its condition name (the PL/pgSQL name; "
                   "the macro name where there is none); kind warning / success: classes 00, 01, 02."],
    "sqlite": ["The primary and extended result codes of src/sqlite.h.in; kind success: SQLITE_OK, SQLITE_ROW, "
               "SQLITE_DONE and the SQLITE_OK_* codes; kind warning: SQLITE_NOTICE, SQLITE_WARNING and their "
               "extended codes (sqlite3_log only)."],
    "manticore": ["The MySQL error codes searchd sends (enum EMYSQL_ERR / MysqlErrors_e of its sources): most errors, "
                  "whatever their cause, are sent as 1064, so the message tells them apart."],
    "sphinx": ["The MySQL error codes of searchd (enum MysqlErrors_e of src/searchd.cpp, Sphinx 2 sources): most "
               "errors are sent as 1064."],
    "sqlserver": ["Every message of sys.messages (language 1033) with its default severity: 0-10 informational, "
                  "11-16 errors the user can correct, 17-19 resource or software errors, 20-25 fatal errors that end "
                  "the connection. No message has a symbolic name. RAISERROR / THROW can send other numbers (50000 "
                  "and up) and other severities."],
}


def generate_from_sources(engine: str, version: str) -> dict:
    from .inventory import fetch
    repo, commit = _inventory_commit(engine, version)
    files, codes, extra = [], [], {}
    if engine in ("mysql", "mariadb"):
        path, text = _first(repo, commit, ["share/messages_to_clients.txt", "share/errmsg-utf8.txt", "sql/share/errmsg-utf8.txt"])
        files.append({"repository": repo, "commit": commit, "files": [path]})
        codes = parse_comp_err(text)
        if engine == "mysql":  # 10000 and up: error-log messages (one file with the client messages until 8.0.18)
            codes = [c for c in codes if c["code"] < 10000]
            codes += parse_client_errmsg(fetch(repo, commit, "include/errmsg.h"))
            files[0]["files"].append("include/errmsg.h")
        else:
            sub = _submodule(repo, commit, "libmariadb")
            codes += parse_client_errmsg(fetch(MARIADB_CLIENT_REPO, sub, "include/errmsg.h"))
            files.append({"repository": MARIADB_CLIENT_REPO, "commit": sub, "files": ["include/errmsg.h"]})
    elif engine == "postgresql":
        path = "src/backend/utils/errcodes.txt"
        codes, classes = parse_errcodes(fetch(repo, commit, path))
        files.append({"repository": repo, "commit": commit, "files": [path]})
        extra["sqlstate_classes"] = classes
    elif engine == "sqlite":
        path = "src/sqlite.h.in"
        codes = parse_sqlite_codes(fetch(repo, commit, path))
        files.append({"repository": repo, "commit": commit, "files": [path]})
    elif engine in ("manticore", "sphinx"):
        path, text = _first(repo, commit, ["src/searchdaemon.h", "src/searchd.cpp"])
        codes = parse_search_enum(text)
        if not codes and path != "src/searchd.cpp":
            path, text = "src/searchd.cpp", fetch(repo, commit, "src/searchd.cpp")
            codes = parse_search_enum(text)
        files.append({"repository": repo, "commit": commit, "files": [path]})
    else:
        raise ValueError(engine)
    seen, unique = set(), []
    for c in codes:  # a code listed twice keeps its first name
        if c["code"] not in seen:
            seen.add(c["code"])
            unique.append(c)
    unique.sort(key=lambda c: (c.get("kind") == "client", parse_code(c["code"])))
    return {"engine": engine, "version": version, "generated_at": dt.date.today().isoformat(), "method": "source",
            "complete": True, "sources": files, "notes": NOTES[engine], **extra, "codes": unique}


def generate_from_server(server) -> dict:
    with server.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT message_id, severity FROM sys.messages WHERE language_id = 1033 ORDER BY message_id")
        codes = [{"code": int(n), "severity": int(s)} for n, s in cur.fetchall()]
    return {"engine": server.engine, "version": server.version, "generated_at": dt.date.today().isoformat(),
            "method": "catalogue", "complete": True, "sources": [{"server": ["sys.messages"]}],
            "notes": NOTES[server.engine], "codes": codes}


def parse_code(code) -> tuple:
    return (0, code, "") if isinstance(code, int) else (1, 0, str(code))


class _Quoted(str):
    """A code written in quotes: SQLSTATEs such as 01008 or 08000 read as numbers in YAML 1.2."""


yaml.SafeDumper.add_representer(_Quoted, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", str(v), style="'"))


def write(doc: dict) -> Path:
    doc = {**doc, "codes": [{**c, "code": _Quoted(c["code"])} if isinstance(c["code"], str) else c for c in doc["codes"]]}
    if "sqlstate_classes" in doc:
        doc["sqlstate_classes"] = {_Quoted(k): v for k, v in doc["sqlstate_classes"].items()}
    path = LIST_DIR / doc["engine"] / f"{doc['version']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "# Generated by `uv run dbspecs error-codes` from the engine's sources / server - do not edit.\n"
    path.write_text(header + yaml.safe_dump(doc, sort_keys=False, width=160, allow_unicode=True,
                                            default_flow_style=None), encoding="utf-8")
    return path


def compare(stored: dict, fresh: dict) -> list[str]:
    a = {c["code"]: c for c in stored["codes"]}
    b = {c["code"]: c for c in fresh["codes"]}
    problems = [f"code {k}: not in the stored list" for k in b if k not in a][:10]
    problems += [f"code {k}: stored but not sent by the server" for k in a if k not in b][:10]
    problems += [f"code {k}: stored {a[k]}, now {b[k]}" for k in a if k in b and a[k] != b[k]][:10]
    return problems


# --- lookup ----------------------------------------------------------------------------------------------------------

def stored_lists(specs: Specs) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for doc in specs.docs.get("errorlist", {}).values():
        out.setdefault(doc["engine"], {})[doc["version"]] = doc
    return out


def resolve_list(specs: Specs, engine: str, version: str) -> dict | None:
    """The list for a version by the rule of the keyword lists (README, "Keyword lists")."""
    from .keywords import _series
    versions = stored_lists(specs).get(engine, {})
    want = parse_version(version)
    for v, doc in versions.items():
        if parse_version(v) == want:
            return doc
    same = [v for v in versions if want[:len(_series(v))] == _series(v)]
    if same:
        return versions[min(same, key=lambda v: (abs(parse_version(v)[-1] - want[len(_series(v))])
                                                  if len(want) > len(_series(v)) else 0, parse_version(v)))]
    older = [v for v in versions if parse_version(v) < want]
    return versions[max(older, key=parse_version)] if older else None


def class_rules(specs: Specs, engine: str, version: str) -> list[dict]:
    doc = next((d for d in specs.docs["errors"].values() if d["engine"] == engine), None)
    return [r for r in (doc or {}).get("classes", []) if in_range(version, r)]


def _norm(code) -> str:
    return str(code).upper()


def classify(specs: Specs, engine: str, version: str, code, message: str | None = None,
             fields: dict | None = None) -> dict:
    """{code, class[, retry][, rule][, name][, sqlstate][, kind][, severity]} for an error: the first class rule in
    range that matches decides, else `other`. A rule matches when its codes (code prefixes; with `extended` also the
    extended codes of a primary code) contain the code, the error's severity (SQL Server: the ERROR token's, `fields`)
    reaches its `min_severity`, and its pattern is found in the message (no message: a rule with a pattern does not
    match). Name, SQLSTATE, kind and default severity come from the version's error list."""
    if isinstance(code, str) and engine != "postgresql" and re.fullmatch(r"-?[0-9]+", code):
        code = int(code)
    out: dict = {"code": code}
    doc = resolve_list(specs, engine, version) if code is not None else None
    if doc:
        entry = next((c for c in doc["codes"] if _norm(c["code"]) == _norm(code)), None)
        if entry:
            out.update({k: v for k, v in entry.items() if k != "code"})
    severity = (fields or {}).get("severity", out.get("severity"))
    for rule in class_rules(specs, engine, version):
        codes = rule.get("codes")
        prefixes = rule.get("code_prefixes")
        if codes is not None or prefixes is not None:
            if code is None:
                continue
            want = {_norm(c) for c in codes or []}
            hit = _norm(code) in want or (rule.get("extended") and isinstance(code, int) and _norm(code & 0xFF) in want) or \
                  (prefixes is not None and any(_norm(code).startswith(_norm(p)) for p in prefixes))
            if not hit:
                continue
        if "min_severity" in rule and (severity is None or int(severity) < rule["min_severity"]):
            continue
        if "pattern" in rule and not re.search(rule["pattern"], message or ""):
            continue
        out["class"] = rule["class"]
        out["rule"] = rule["id"]
        if "retry" in rule:
            out["retry"] = rule["retry"]
        return out
    out["class"] = "other"
    return out


def bundle_section(specs: Specs) -> dict:
    """Per engine: the listed versions, the notes, PostgreSQL's SQLSTATE class titles and the codes: one entry per code
    and set of fields (name, SQLSTATE, kind, severity) with the version ranges it has them in, so a code an engine
    renamed or reassigned appears once per meaning (README, "Error catalogue and classes"). Ranges are computed over
    the listed versions: resolve a version to a listed one first (the rule of the keyword lists), then test that."""
    from .types import ranges

    out = {}
    for engine, docs in sorted(stored_lists(specs).items()):
        versions = sorted(docs, key=parse_version)
        lists = [{_norm(c["code"]): c for c in docs[v]["codes"]} for v in versions]
        order: dict[str, object] = {}
        for d in lists:
            for key, c in d.items():
                order.setdefault(key, c["code"])
        codes = []
        for key in sorted(order, key=lambda k: parse_code(order[k])):
            found = [d.get(key) for d in lists]
            variants: list[dict] = []
            for c in found:
                if c and c not in variants:
                    variants.append(c)
            for variant in variants:
                codes.append({**variant, "versions": ranges(versions, [c == variant for c in found])})
        newest = docs[versions[-1]]
        entry = {"method": newest["method"], "complete": all(docs[v]["complete"] for v in versions),
                 "versions": versions, "notes": newest.get("notes", [])}
        if newest.get("sqlstate_classes"):
            entry["sqlstate_classes"] = {k: v for d in (docs[v].get("sqlstate_classes", {}) for v in versions)
                                         for k, v in d.items()}
        entry["codes"] = codes
        out[engine] = entry
    return out
