"""Generate keyword lists per engine version from real servers / libraries.

reserved = the word fails as an unquoted column name. This is probed for every engine, so the
meaning is the same everywhere (server flags differ: MySQL RESERVED, PostgreSQL catcode, MariaDB
none).
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import yaml

from .servers import Server, fetch_dicts
from .specs import ROOT, Specs, load_yaml, parse_version, variant_for

KEYWORD_DIR = ROOT / "keywords"

# Seed for engines without a keyword list (SQL Server): T-SQL keyword names. Only a candidate list -
# which of them are reserved is decided by probing the server.
TSQL_CANDIDATES = """
ADD ALL ALTER AND ANY AS ASC AUTHORIZATION BACKUP BEGIN BETWEEN BREAK BROWSE BULK BY CASCADE CASE
CHECK CHECKPOINT CLOSE CLUSTERED COALESCE COLLATE COLUMN COMMIT COMPUTE CONSTRAINT CONTAINS
CONTAINSTABLE CONTINUE CONVERT CREATE CROSS CURRENT CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP
CURRENT_USER CURSOR DATABASE DBCC DEALLOCATE DECLARE DEFAULT DELETE DENY DESC DISK DISTINCT
DISTRIBUTED DOUBLE DROP DUMP ELSE END ERRLVL ESCAPE EXCEPT EXEC EXECUTE EXISTS EXIT EXTERNAL FETCH
FILE FILLFACTOR FOR FOREIGN FREETEXT FREETEXTTABLE FROM FULL FUNCTION GOTO GRANT GROUP HAVING
HOLDLOCK IDENTITY IDENTITY_INSERT IDENTITYCOL IF IN INDEX INNER INSERT INTERSECT INTO IS JOIN KEY
KILL LEFT LIKE LINENO LOAD MERGE NATIONAL NOCHECK NONCLUSTERED NOT NULL NULLIF OF OFF OFFSETS ON
OPEN OPENDATASOURCE OPENQUERY OPENROWSET OPENXML OPTION OR ORDER OUTER OVER PERCENT PIVOT PLAN
PRECISION PRIMARY PRINT PROC PROCEDURE PUBLIC RAISERROR READ READTEXT RECONFIGURE REFERENCES
REPLICATION RESTORE RESTRICT RETURN REVERT REVOKE RIGHT ROLLBACK ROWCOUNT ROWGUIDCOL RULE SAVE
SCHEMA SECURITYAUDIT SELECT SEMANTICKEYPHRASETABLE SEMANTICSIMILARITYDETAILSTABLE
SEMANTICSIMILARITYTABLE SESSION_USER SET SETUSER SHUTDOWN SOME STATISTICS SYSTEM_USER TABLE
TABLESAMPLE TEXTSIZE THEN TO TOP TRAN TRANSACTION TRIGGER TRUNCATE TRY_CONVERT TSEQUAL UNION UNIQUE
UNPIVOT UPDATE UPDATETEXT USE USER VALUES VARYING VIEW WAITFOR WHEN WHERE WHILE WITH WITHIN
WRITETEXT
""".split()

PROBES = {
    # statement that succeeds iff the word can be an unquoted column name; cleanup after success
    "mysql": ("CREATE TEMPORARY TABLE kw_probe ({w} INT)", "DROP TEMPORARY TABLE kw_probe"),
    "mariadb": ("CREATE TEMPORARY TABLE kw_probe ({w} INT)", "DROP TEMPORARY TABLE kw_probe"),
    "postgresql": ("CREATE TEMPORARY TABLE kw_probe ({w} INT)", "DROP TABLE kw_probe"),
    "sqlserver": ("DECLARE @kw_probe TABLE ({w} INT)", None),
    "sqlite": ("CREATE TEMP TABLE kw_probe ({w} INT)", "DROP TABLE kw_probe"),
    # Manticore's CREATE TABLE accepts almost any word as column name, its SELECT parser does
    # not: probe the select list against an existing table and count only syntax errors
    # ("unknown column" means the word was parsed as an identifier).
    # Sphinx: 2.x has no CREATE TABLE - probe against the fixture index of tests/images/sphinx-*
    "sphinx": {
        "probe": "SELECT {w} FROM probe_rt",
        "reserved_error": "syntax error",
    },
    "manticore": {
        "setup": "CREATE TABLE kw_probe (f TEXT, a INT)",
        "probe": "SELECT {w} FROM kw_probe",
        "reserved_error": "syntax error",
        "teardown": "DROP TABLE IF EXISTS kw_probe",
    },
}

# words of Manticore's SQL grammar that the keyword lists of the SQL engines do not contain
MANTICORE_CANDIDATES = """
AGENT ATTACH ATTRIBUTES BIGINT CALL CLUSTER COLUMNAR DISTRIBUTED FACET FLOAT FLUSH FREEZE GROUPBY
HOSTNAMES IMPORT INDEXES JOIN KILLLIST KNN LOGS MATCH META MULTI MULTI64 OPTIMIZE OPTION PERCOLATE
PLAN PLUGINS PQ PROFILE QUERY RAMCHUNK RECONFIGURE RELOAD RTINDEX SETTINGS SNIPPET STATUS SYSVAR
TABLES THREADS TIMESTAMP TOKENIZE UINT UNFREEZE WEIGHT WITHIN
""".split()


_stored: dict[str, dict[str, dict]] | None = None
_resolved: dict[tuple[str, str], tuple[dict, bool] | None] = {}


def stored_files() -> dict[str, dict[str, dict]]:
    """engine -> version -> document. Read once per process (validate and the highlight / completion checks ask
    tens of thousands of times); write() drops the cache. Callers must not change the result."""
    global _stored
    if _stored is None:
        out: dict[str, dict[str, dict]] = {}
        for path in sorted(KEYWORD_DIR.glob("*/*.yaml")):
            doc = load_yaml(path)
            out.setdefault(doc["engine"], {})[doc["version"]] = doc
        _stored = out
    return _stored


def forget_stored() -> None:
    """Drop the cached keyword files (after writing one)."""
    global _stored
    _stored = None
    _resolved.clear()


def _series(version: str) -> tuple[int, ...]:
    """Version without its last component: 8.0.46 -> (8, 0), 17.12 -> (17,), 14.0.3570 -> (14, 0)."""
    parts = tuple(int(p) for p in version.split("."))
    return parts[:-1] if len(parts) > 1 else parts


def resolve(engine: str, version: str) -> tuple[dict, bool] | None:
    """Keyword data for a version (README, "Keyword lists"): the same version, else the closest list of
    the same series (the older one on a tie), else the newest list of an older series. Returns
    (document, exact)."""
    key = (engine, str(version))
    if key not in _resolved:
        _resolved[key] = _resolve(engine, version)
    return _resolved[key]


def _resolve(engine: str, version: str) -> tuple[dict, bool] | None:
    versions = stored_files().get(engine, {})
    want = parse_version(version)
    for v, doc in versions.items():
        if parse_version(v) == want:
            return doc, True
    same = [v for v in versions if want[:len(_series(v))] == _series(v)]
    if same:
        best = min(same, key=lambda v: (abs(int(v.split(".")[-1]) - want[len(_series(v))]), parse_version(v)))
        return versions[best], False
    older = [v for v in versions if _series(v) < want[:len(_series(v))]]
    if older:
        return versions[max(older, key=parse_version)], False
    return None


def _server_list(specs: Specs, server: Server, conn) -> list[str] | None:
    if server.engine == "sqlite":
        resp = server.worker.request({"op": "keywords"})
        return resp.get("words") if resp.get("ok") else None
    query = specs.get("query", "lexical.keywords")
    var = variant_for(query, server.engine, server.version)
    if not var:
        return None
    sql = (specs.path("query", "lexical.keywords").parent / var["file"]).read_text(encoding="utf-8")
    with conn.cursor() as cur:
        cur.execute(sql)
        return [r["word"] for r in fetch_dicts(cur)]


def _candidates(engine: str) -> set[str]:
    words = set({"sqlserver": TSQL_CANDIDATES, "manticore": MANTICORE_CANDIDATES,
                 "sphinx": MANTICORE_CANDIDATES}.get(engine, ()))
    for eng, versions in stored_files().items():
        for doc in versions.values():
            if doc["complete"] or eng == engine:
                words |= set(doc["reserved"]) | set(doc.get("nonreserved", []))
    from .inventory import stored  # keywords an inventory knows without a grammar (SQL Server: the docs list)
    for doc in stored().get(engine, {}).values():
        if any(src["kind"] == "grammar" for src in doc["sources"]):
            continue  # engines with a parser grammar get complete lists from it
        words |= {i["id"][3:] for i in doc["items"] if i["kind"] == "keyword" and not i.get("group")
                  and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", i["id"][3:])}
        # function and predicate names can be reserved too (SQL Server 2025: REGEXP_LIKE)
        words |= {i["id"][5:] for i in doc["items"] if i["kind"] == "function" and re.fullmatch(r"[A-Z_][A-Z0-9_]*", i["id"][5:])}
    if engine == "sqlserver":
        words |= {"REGEXP_LIKE"}  # a predicate since 2025 - no function page name gives it
    return words


def _probe_reserved(server: Server, conn, words) -> set[str]:
    probe = PROBES[server.engine]
    if isinstance(probe, tuple):
        probe = {"probe": probe[0], "cleanup": probe[1]}
    reserved = set()
    with conn.cursor() as cur:
        if probe.get("setup"):
            cur.execute(probe["setup"])
        try:
            for w in sorted(words):
                if not w.replace("_", "").isalnum() or w[0].isdigit():
                    continue
                try:
                    cur.execute(probe["probe"].format(w=w))
                except Exception as e:  # autocommit: a failed statement leaves no state
                    if re.search(probe.get("reserved_error", ""), str(e)):
                        reserved.add(w)
                    continue
                if probe.get("cleanup"):
                    cur.execute(probe["cleanup"])
        finally:
            if probe.get("teardown"):
                cur.execute(probe["teardown"])
    return reserved


def _grammar_list(engine: str, version: str) -> list[str] | None:
    """Keywords of the parser grammar, from the engine's inventory (inventory/<engine>/<version>.yaml)."""
    from .inventory import stored
    doc = stored().get(engine, {}).get(version)
    if not doc or not any(src["kind"] == "grammar" for src in doc["sources"]):
        return None  # no parser grammar (SQL Server: reserved words from the docs only) - probe instead
    # words only: MySQL's sql/lex.h also lists operators (&&, <=>, ...)
    return [i["id"][3:] for i in doc["items"] if i["kind"] == "keyword" and not i.get("group") and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", i["id"][3:])]


def generate(specs: Specs, server: Server) -> dict:
    with server.connect() as conn:
        words = _server_list(specs, server, conn)
        method = ("c-api" if server.engine == "sqlite" else "server-query") if words else "probe"
        grammar = None if words else _grammar_list(server.engine, server.version)
        if grammar:
            method, words = "grammar", grammar
        complete = words is not None
        candidates = set(w.upper() for w in (words or _candidates(server.engine)))
        probe_words = candidates | (_candidates(server.engine) if grammar else set())
        reserved = _probe_reserved(server, conn, probe_words)
    doc = {
        "engine": server.engine,
        "version": server.version,
        "generated_at": dt.date.today().isoformat(),
        "method": method,
        "complete": complete,
    }
    if not complete:
        doc["candidates"] = len(candidates)
        doc["notes"] = ["The server has no keyword list: candidate words (keywords of other engines"
                        + {"sqlserver": " and T-SQL keyword names",
                           "manticore": " and words of Manticore's grammar"}.get(server.engine, "")
                        + ") were probed"
                        + (" as SELECT list items (CREATE TABLE accepts most of them as column names)"
                           if server.engine == "manticore" else "") + ". Only reserved words are known; reserved words that no other list"
                        " contains can be missing."]
    if method == "grammar":
        doc["notes"] = ["All keywords of the server's SQL parsers (from its grammar at the build commit, see "
                        "inventory/); reserved = rejected by the probe statement, also probed for keywords of other "
                        "engines (function-like words such as DATE are reserved without being grammar keywords)."]
    doc["reserved"] = sorted(reserved)
    doc["nonreserved"] = sorted(candidates - reserved) if complete else []
    return doc


def write(doc: dict) -> Path:
    path = KEYWORD_DIR / doc["engine"] / f"{doc['version']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "# Generated by `uv run dbspecs keywords` from a real server/library - do not edit.\n"
    path.write_text(header + yaml.safe_dump(doc, sort_keys=False, width=100), encoding="utf-8")
    forget_stored()
    return path


def compare(stored: dict, fresh: dict) -> list[str]:
    problems = []
    for key in ("reserved", "nonreserved"):
        a, b = set(stored.get(key, [])), set(fresh.get(key, []))
        if a != b:
            problems.append(f"{key}: +{sorted(b - a)[:5]} -{sorted(a - b)[:5]}")
    return problems
