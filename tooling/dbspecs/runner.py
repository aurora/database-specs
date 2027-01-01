"""Run capability probes and test cases against real servers."""

from __future__ import annotations

import datetime as dt
import re
from fnmatch import fnmatchcase
from dataclasses import dataclass, field

from .servers import Server, fetch_dicts
from .specs import (Specs, apply_transform, implementation_for, in_range, operation_sql, parse_version, query_sql,
                    statement_for, variant_for)
from .lexer import lexer_for
from .syntax import examples_for, grammar_accepts, grammar_should_accept, server_should_accept, server_sql


@dataclass
class Result:
    target: str
    version: str
    kind: str  # probe | test
    id: str
    outcome: str  # pass | fail | observed | skip | gap (syntax: a known grammar gap, the server agreed with expect)
    detail: str = ""
    observed: str | None = None  # for probes: supported/unsupported
    texts: list | None = None  # for detection: [{query, text}] the server answered (query null = handshake)
    cached: bool | None = None  # syntax: the server's answer came from the syntax result cache

    def as_dict(self):
        return {k: v for k, v in self.__dict__.items() if v not in (None, "")}


@dataclass
class Report:
    results: list[Result] = field(default_factory=list)

    def add(self, r: Result):
        self.results.append(r)
        return r

    def failed(self):
        return [r for r in self.results if r.outcome == "fail"]


KIND_ALIASES = {"capability": "probe", "case": "test"}


def selected(only: list[str] | None, kind: str, item_id: str | None = None) -> bool:
    """--only patterns: `kind` or `kind:id` (fnmatch, id without its `#...` suffix), e.g. `syntax:dml.update`,
    `probe:dml.*`, `keywords`. Without an id, true when any pattern names the kind. A tuple of such lists is their
    intersection (a boundary target's selection within --only)."""
    if not only:
        return True
    if isinstance(only, tuple):
        return all(selected(part, kind, item_id) for part in only)
    base = item_id.split("#", 1)[0] if item_id is not None else None
    for pattern in only:
        kind_pat, _, id_pat = pattern.partition(":")
        if not fnmatchcase(kind, KIND_ALIASES.get(kind_pat, kind_pat)):
            continue
        if not id_pat or base is None or fnmatchcase(base, id_pat):
            return True
    return False


def _exec_all(conn, statements, count_sets: bool = False) -> int | tuple[int, int]:
    """Run statements; with count_sets, returns (result sets, rows of the first set) of the last one."""
    sets = nrows = 0
    with conn.cursor() as cur:
        for sql in statements:
            if sql.strip():  # rendered templates can leave empty optional steps
                cur.execute(sql)
                if not count_sets:
                    continue
                sets = 1 if cur.description else 0
                nrows = len(cur.fetchall()) if cur.description else 0
                nextset = getattr(cur, "nextset", None)  # the SQLite worker cursor has a single result set
                while nextset and nextset():
                    sets += 1 if cur.description else 0
    return (sets, nrows) if count_sets else sets


def _statements(items, version: str) -> list[str]:
    """Setup/cleanup entries: plain SQL strings or {sql, since, until} objects."""
    out = []
    for item in items or []:
        if isinstance(item, str):
            out.append(item)
        elif in_range(version, item):
            out.append(item["sql"])
    return out


def _cleanup(server: Server, statements):
    if not statements:
        return
    try:
        with server.connect() as conn:
            for sql in statements:
                try:
                    _exec_all(conn, [sql])
                except Exception:
                    pass
    except Exception:
        pass


# --- probes -----------------------------------------------------------------

def run_probes(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    for cap_id, cap in sorted(specs.docs["capability"].items()):
        if not selected(only, "probe", cap_id):
            continue
        for probe in cap.get("probes", []):
            if server.engine not in probe["engines"] or not in_range(server.version, probe):
                continue
            name = cap_id + (f"#{probe['name']}" if "name" in probe else "")
            try:
                with server.connect() as conn:
                    _exec_all(conn, probe.get("setup", []))
                    try:
                        ok, err = True, ""
                        if "result_sets" in probe or "rows" in probe:
                            sets, nrows = _exec_all(conn, probe["statements"], True)
                            if sets < probe.get("result_sets", 0):
                                ok, err = False, f"{sets} result set(s), expected {probe['result_sets']}"
                            elif "rows" in probe and nrows != probe["rows"]:
                                ok, err = False, f"{nrows} row(s), expected {probe['rows']}"
                        else:
                            _exec_all(conn, probe["statements"])
                        if ok and "check" in probe:
                            with conn.cursor() as cur:
                                cur.execute(probe["check"])
                                ok = bool(cur.fetchone()[0])
                            err = "" if ok else "check returned false"
                    except Exception as exc:  # the statement under test failed
                        ok, err = False, f"{type(exc).__name__}: {exc}".splitlines()[0]
            except Exception as exc:  # setup failed -> probe itself is broken
                report.add(Result(server.target["id"], server.version, "probe", name, "fail",
                                  f"probe setup failed: {exc}"))
                continue
            finally:
                _cleanup(server, probe.get("cleanup", []))

            if probe.get("invert"):
                ok, err = (not ok), ("" if not ok else "statements succeeded but should fail")
            observed = "supported" if ok else "unsupported"
            stmt = statement_for(cap["support"].get(server.engine, []), server.version)
            declared = stmt["status"] if stmt else "unknown"
            if declared == "unknown":
                outcome, detail = "observed", f"declared unknown, probe says {observed}"
            elif (declared in ("supported", "partial")) == ok:
                outcome, detail = "pass", ""
            else:
                outcome, detail = "fail", f"declared {declared}, probe says {observed}. {err}".strip()
            report.add(Result(server.target["id"], server.version, "probe", name, outcome, detail, observed))


# --- tests ------------------------------------------------------------------

def _resolve_params(params: dict, server: Server) -> dict:
    def sub(v):
        if not isinstance(v, str):
            return v
        v = v.replace("{{schema}}", server.schema)
        bg = getattr(server, "background", None)
        return v.replace("{{background_session}}", str(bg["session_id"])) if bg else v
    return {k: sub(v) for k, v in params.items()}


class _Background:
    """A second session running one long statement in a thread (for cancel / kill tests)."""

    def __init__(self, specs: Specs, server: Server, sql: str):
        import threading
        import time
        self.error = None
        self.session_id = None
        self.started = time.monotonic()
        self.finished = None
        id_query = specs.get("engine", server.engine)["identification"]["session_id_query"]
        ready = threading.Event()

        def run():
            try:
                conn = server.connect()
                with conn.cursor() as cur:
                    cur.execute(id_query)
                    self.session_id = int(cur.fetchone()[0])
                    ready.set()
                    cur.execute(sql)
                    try:
                        cur.fetchall()
                    except Exception:
                        pass
                conn.close()
            except Exception as exc:  # expected when cancelled / killed
                self.error = f"{type(exc).__name__}: {exc}".splitlines()[0]
            finally:
                ready.set()
                self.finished = time.monotonic()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        ready.wait(30)
        time.sleep(1.5)  # let the statement start before it is cancelled

    def wait(self, timeout: float) -> float:
        self.thread.join(timeout)
        return (self.finished or float("inf")) - self.started


def _render_operation(specs: Specs, op_id: str, server: Server, params: dict) -> list[str]:
    op = specs.get("operation", op_id)
    impl = implementation_for(op, server.engine, server.version)
    if not impl:
        raise RuntimeError(f"operation {op_id} not available for {server.engine} {server.version}")
    if impl.get("method") == "protocol":
        raise RuntimeError(f"operation {op_id} uses a protocol call; not testable via SQL")
    lexical = specs.get("lexical", specs.get("engine", server.engine)["lexical"])
    return operation_sql(op, impl, lexical, params, server.version)


def _operation_impl(specs: Specs, op_id: str, server: Server) -> dict:
    op = specs.get("operation", op_id)
    return statement_for(op["implementations"].get(server.engine, []), server.version) or {}


def _run_operation(specs: Specs, server: Server, conn, op_id: str, params: dict) -> list[dict]:
    """Execute all rendered statements; return the rows of the last one that produced a result."""
    rows: list[dict] = []
    with conn.cursor() as cur:
        for sql in _render_operation(specs, op_id, server, params):
            if not sql.strip():
                continue
            cur.execute(sql)
            if cur.description:
                rows = fetch_dicts(cur)
    return rows


def _result_text(rows: list[dict], impl: dict) -> str:
    """The text an operation returns (e.g. DDL): result_column by name or 1-based position."""
    if not rows:
        raise RuntimeError("operation returned no rows")
    col = impl.get("result_column", 1)
    row = rows[0]
    value = list(row.values())[col - 1] if isinstance(col, int) else row[col]
    return value.decode() if isinstance(value, (bytes, bytearray)) else value


def _run_query(specs: Specs, server: Server, conn, query_id: str, params: dict) -> tuple[list[dict], list[str]]:
    query = specs.get("query", query_id)
    var = variant_for(query, server.engine, server.version)
    if not var:
        return [], [f"no variant of {query_id} for {server.engine} {server.version}"]
    sql = (specs.path("query", query_id).parent / var["file"]).read_text(encoding="utf-8")
    lexical = specs.get("lexical", specs.get("engine", server.engine)["lexical"])
    sql, bind = query_sql(var, sql, lexical, params, server.version)
    with conn.cursor() as cur:
        cur.execute(server.format_sql(sql, lexer_for(specs, server.engine, server.version)), bind or None)
        rows = fetch_dicts(cur)
    problems = []
    try:
        rows = apply_transform(var, rows, params, query["result"]["columns"])
    except (KeyError, ValueError) as exc:
        return rows, [f"transform failed: {exc}"]
    expected_cols = [c["name"] for c in query["result"]["columns"]] + [e["name"] for e in var.get("extra_columns", [])]
    if rows and list(rows[0]) != expected_cols:
        problems.append(f"columns {list(rows[0])} != contract {expected_cols}")
    problems += _check_contract(query, rows)
    return rows, problems


def _step_params(step: dict, server: Server) -> dict:
    return _resolve_params({**step.get("params", {}),
                            **step.get("params_by_engine", {}).get(server.engine, {})}, server)


def _roundtrip(specs: Specs, server: Server, conn, spec: dict) -> list[str]:
    """Snapshot introspection, reconstruct DDL, drop, re-run the DDL, compare the snapshot."""
    def snapshot():
        out = []
        for c in spec["compare"]:
            rows, problems = _run_query(specs, server, conn, c["query"], _step_params(c, server))
            if problems:
                raise RuntimeError(f"{c['query']}: {problems[0]}")
            out.append((c["query"], rows))
        return out

    before = snapshot()
    impl = _operation_impl(specs, spec["operation"], server)
    ddl = _result_text(_run_operation(specs, server, conn, spec["operation"], _step_params(spec, server)), impl)
    _exec_all(conn, _statements(spec["drop"].get(server.engine), server.version))
    try:
        server.run_script(conn, ddl, lexer_for(specs, server.engine, server.version))
    except Exception as exc:
        return [f"reconstructed DDL failed: {exc}".splitlines()[0] + f" -- DDL: {ddl[:300]!r}"]
    problems = []
    for (qid, old), (_, new) in zip(before, snapshot()):
        if old != new:
            diff = next(((o, n) for o, n in zip(old, new) if o != n), (len(old), len(new)))
            problems.append(f"{qid} differs after round trip: {diff}")
    return problems


def _check_contract(query: dict, rows: list[dict]) -> list[str]:
    """Every row must match the declared column types, nullability and enums."""
    problems = []
    for col in query["result"]["columns"]:
        name = col["name"]
        for row in rows:
            v = row.get(name)
            if v is None:
                if not col["nullable"]:
                    problems.append(f"{name} is NULL but declared NOT NULL")
                    break
                continue
            t = col["type"]
            ok = (t == "string" and isinstance(v, str)) \
                or (t == "integer" and isinstance(v, int) and not isinstance(v, bool)) \
                or (t == "boolean" and (isinstance(v, bool) or v in (0, 1)))
            if not ok:
                problems.append(f"{name}: {v!r} ({type(v).__name__}) is not {t}")
                break
            if "enum" in col and v not in col["enum"]:
                problems.append(f"{name}: {v!r} not in {col['enum']}")
                break
    return problems


def _check(expect: dict, rows: list[dict], server: Server) -> list[str]:
    problems = []
    if "row_count" in expect and len(rows) != expect["row_count"]:
        problems.append(f"row_count {len(rows)} != {expect['row_count']}")
    for exp in expect.get("rows", []):
        if "engine" in exp and exp["engine"] != server.engine:
            continue
        if not in_range(server.version, exp):
            continue
        matches = [r for r in rows if all(r.get(k) == v for k, v in exp["match"].items())]
        want = exp.get("count", 1)
        if len(matches) != want:
            problems.append(f"{exp['match']}: {len(matches)} matching rows, expected {want}")
            continue
        if want != 1:
            continue
        row = matches[0]
        for k, pattern in exp.get("matches", {}).items():
            got = row.get(k)
            if isinstance(got, int) and not isinstance(got, bool):
                got = str(got)  # an integer column matches by its decimal text
            if not isinstance(got, str) or not re.search(pattern, got, re.S):
                problems.append(f"{exp['match']} {k}: {got!r} does not match /{pattern}/")
        for k, v in exp.get("values", {}).items():
            got = row.get(k)
            if isinstance(v, bool) and isinstance(got, int):
                got = bool(got)
            if got != v:
                problems.append(f"{exp['match']} {k}: got {got!r}, expected {v!r}")
    return problems


def _missing_variant(specs: Specs, test: dict, server: Server) -> str | None:
    """First query / operation a test needs that has no variant for this server version."""
    for step in test["steps"]:
        if "engines" in step and not (server.engine in step["engines"]
                                      and in_range(server.version, step["engines"][server.engine])):
            continue
        queries = [step["query"]] if "query" in step else []
        ops = [step["operation"]] if "operation" in step else []
        if "roundtrip" in step:
            ops.append(step["roundtrip"]["operation"])
            queries += [c["query"] for c in step["roundtrip"]["compare"]]
        for q in queries:
            if variant_for(specs.get("query", q), server.engine, server.version) is None:
                return f"no variant of {q} for {server.version} (documented gap)"
        for o in ops:
            if implementation_for(specs.get("operation", o), server.engine, server.version) is None:
                return f"operation {o} not available for {server.version}"
    return None


def run_split(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Split tests (tests/split): run the script as a client would - unit by unit, re-lexing the rest after a unit that
    changes a lexical setting (README, "Setting changes") with the value read back from the server - and compare the
    units with the expected ones."""
    from .lexer import split
    from .syntax import lexical_for

    for test_id, test in sorted(specs.docs["split"].items()):
        if not selected(only, "split", test_id) or server.engine not in test["engines"]:
            continue
        if not in_range(server.version, test.get("versions", {}).get(server.engine, {})):
            report.add(Result(server.target["id"], server.version, "split", test_id, "skip",
                              "outside the test's version range"))
            continue
        session = test.get("session", {}).get(server.engine, {})
        settings = dict(session.get("settings", {}))
        reads = {e["setting"]: e["read"] for e in lexical_for(specs, server.engine).get("setting_changes", [])}
        script = test["script"]
        problems: list[str] = []
        got: list = []

        def shape(u, base):
            extra = {}
            if u.repeat is not None:
                extra["repeat"] = u.repeat
            if not u.complete:
                extra["complete"] = False
            if u.kind == "client-command":
                extra["kind"] = "client-command"
            if u.changes_setting:
                extra["changes_setting"] = u.changes_setting
            text = script[base + u.start:base + u.end]
            return {"text": text, **extra} if extra else text

        def normal(u):
            if isinstance(u, str):
                return u
            u = {k: v for k, v in u.items() if not (k == "complete" and v is True)}
            if isinstance(u.get("changes_setting"), str):
                u["changes_setting"] = [u["changes_setting"]]
            return u if len(u) > 1 else u["text"]

        try:
            with server.connect() as conn:
                _exec_all(conn, session.get("statements", []))
                _exec_all(conn, test.get("setup", {}).get(server.engine, []))
                base, terminator, n = 0, None, 0
                while True:
                    lexer = lexer_for(specs, server.engine, server.version, settings)
                    rest = script[base:]
                    units = split(lexer, rest, terminator, **test.get("options", {}))
                    delimiters = [t for t in lexer.tokens(rest, terminator) if t.kind == "delimiter-command"]
                    relex = None
                    for u in units:
                        n += 1
                        got.append(shape(u, base))
                        text = rest[u.start:u.end]
                        if test.get("run") == "none":
                            continue
                        if u.kind == "client-command":
                            # never sent by a client; the server must not take it as SQL
                            try:
                                _exec_all(conn, [text])
                                problems.append(f"unit {n} is a client command but the server ran it")
                            except Exception:
                                pass
                            continue
                        try:
                            _exec_all(conn, [text] * (u.repeat or 1))
                        except Exception as exc:
                            if u.complete:
                                problems.append(f"unit {n} failed: {str(exc).splitlines()[0]}")
                            relex = None
                            break
                        if not u.complete:
                            problems.append(f"unit {n} is unfinished but the server ran it")
                        if u.changes_setting:
                            for name in u.changes_setting:
                                with conn.cursor() as cur:
                                    cur.execute(reads[name])
                                    settings[name] = str(cur.fetchone()[0])
                            before = [t for t in delimiters if t.end <= u.end]
                            terminator = before[-1].terminator if before else terminator
                            relex = base + u.end
                            break
                    if relex is None:
                        break
                    base = relex
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        finally:
            _cleanup(server, test.get("cleanup", {}).get(server.engine))
        expected = [normal(u) for u in test["units"]]
        if got != expected:
            problems.insert(0, f"split into {got!r}, expected {expected!r}")
        report.add(Result(server.target["id"], server.version, "split", test_id, "fail" if problems else "pass",
                          "; ".join(problems)))


def run_completion(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Completion tests (tests/completion): the reference answers at the server's version, and every completed
    statement runs on the server (README, "Completion")."""
    from .completion import case_applies, check_case, completed_sql

    for test_id, test in sorted(specs.docs["completion"].items()):
        if not selected(only, "completion", test_id) or server.engine not in test["engines"]:
            continue
        if not in_range(server.version, test.get("versions", {}).get(server.engine, {})):
            report.add(Result(server.target["id"], server.version, "completion", test_id, "skip",
                              "outside the test's version range"))
            continue
        problems = []
        cases = [c for c in test["cases"] if case_applies(c, server.engine, server.version)]
        for case in cases:
            problems += check_case(specs, case, server.engine, server.version)
        try:
            with server.connect() as conn:
                _exec_all(conn, _statements(test.get("setup", {}).get(server.engine), server.version))
                for case in cases:
                    if "complete" in case:
                        sql = completed_sql(specs, server.engine, server.version, case, case["complete"])
                        try:
                            _exec_all(conn, [sql])
                        except Exception as exc:
                            problems.append(f"completed {sql!r} failed: {str(exc).splitlines()[0]}")
                    for text in case.get("reject", []):  # a value of a slot the answer must not offer
                        sql = completed_sql(specs, server.engine, server.version, case, text)
                        try:
                            _exec_all(conn, [sql])
                            problems.append(f"{sql!r} ran, but the case says a client must not offer {text!r} there")
                        except Exception:
                            pass
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        finally:
            _cleanup(server, _statements(test.get("cleanup", {}).get(server.engine), server.version))
        report.add(Result(server.target["id"], server.version, "completion", test_id, "fail" if problems else "pass",
                          "; ".join(problems)))


def run_name_roles(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Name roles (tests/name-roles): on the target the cases were collected from, the server misses the same kinds of
    names (README, "Name roles")."""
    from .name_roles import server_problems

    for doc_id, doc in sorted(specs.docs["name-roles-test"].items()):
        if doc["target"] != server.target["id"] or not selected(only, "name-roles", doc_id):
            continue
        try:
            problems = server_problems(specs, server, doc)
        except Exception as exc:
            problems = [f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}"]
        report.add(Result(server.target["id"], server.version, "name-roles", doc_id, "fail" if problems else "pass",
                          "; ".join(problems)))


def run_diagnostics(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Syntax diagnostics (tests/diagnostics): the reference answer at the server's version, and the server's own: it
    runs an `ok` statement, and reports a syntax error for the others, at the same place - unless the case says
    otherwise (`server`)."""
    from .diagnostics import check_case, sent_statement, server_range
    from .errorcodes import classify
    from .errors import case_applies, locate, mark, parse_case

    for test_id, test in sorted(specs.docs["diagnostics-test"].items()):
        if not selected(only, "diagnostics", test_id) or server.engine not in test["engines"]:
            continue
        problems = []
        try:
            for case in test["cases"]:
                if not case_applies(case, server.engine, server.version):
                    continue
                problems += check_case(specs, case, server.engine, server.version)
                sent, offset = sent_statement(specs, case, server.engine, server.version)
                syn = specs.get("syntax", case["syntax"]) if "syntax" in case else {}
                fixture = syn if syn and syn["grammars"][server.engine].get("wrap") else {}  # what the wrap refers to
                with server.connect() as conn:
                    _exec_all(conn, test.get("setup", {}).get(server.engine, [])
                              + _statements(fixture.get("setup", {}).get(server.engine), server.version))
                    _exec_all(conn, [f"SET {k} {v}" if server.engine == "sqlserver" else f"SET {k} = '{v}'"
                                     for k, v in case.get("settings", {}).items()])
                    try:
                        _exec_all(conn, [sent])
                        warned = _first_warning(conn) if case.get("severity") == "warning" else None
                        error = (warned["code"], warned["message"], {}) if warned else None
                    except Exception as exc:
                        error = server.error_info(exc)
                _cleanup(server, _statements(fixture.get("cleanup", {}).get(server.engine), server.version)
                         + test.get("cleanup", {}).get(server.engine, []))
                code, message, fields = error or (None, "", {})
                if error and code is None and server.engine == "sqlite":
                    code = 1
                syntax = bool(error) and classify(specs, server.engine, server.version, code, message)["class"] == "syntax"
                told = case.get("server") if case.get("server") in ("none", "runs", "other-error") else None
                want_error = {"runs": "none", "other-error": "other"}.get(told, "none" if case["status"] == "ok" else "syntax")
                if ("syntax" if syntax else "other" if error else "none") != want_error:
                    problems.append(f"{case['sql']!r}: status {case['status']}, but the server "
                                    + (f"reports {code} {message!r}" if error else "runs it"))
                    continue
                if not syntax or offset is None:
                    continue
                got = locate(specs, server.engine, server.version, sent, code, message, fields)
                rng = None
                if got and "start" in got:  # what a wrap has after the text is its end
                    rng = tuple(min(got[k] - offset, len(parse_case(case["sql"])[0])) for k in ("start", "end"))
                if told == "none":
                    if rng and not case.get("severity"):
                        problems.append(f"{case['sql']!r}: the server's error has a place: {mark(parse_case(case['sql'])[0], rng)!r}")
                    continue
                sql, want = parse_case(case["sql"])[0], server_range(specs, case, server.engine)
                if want is None:  # no-grammar: the answer has no place
                    continue
                if rng and want[0] == want[1] and rng[0] >= want[0] and not sql[want[0]:rng[1]].strip():
                    continue  # both at the end of the text
                if rng != want:
                    problems.append(f"{case['sql']!r}: the server's error is at {mark(sql, rng)!r} ({code} {message!r})")
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        report.add(Result(server.target["id"], server.version, "diagnostics", test_id, "fail" if problems else "pass",
                          "; ".join(problems)))


def run_errors(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Error location tests (tests/errors): each statement fails on the server with the expected code, and the
    location rules give the marked range from what the server sent (README, "Server errors"). The errors as sent are
    kept in the result (`texts`), for consumers that replay the rules."""
    from .errors import case_applies, locate, mark, parse_case

    for test_id, test in sorted(specs.docs["errors-test"].items()):
        if not selected(only, "errors", test_id) or server.engine not in test["engines"]:
            continue
        if not in_range(server.version, test.get("versions", {}).get(server.engine, {})):
            report.add(Result(server.target["id"], server.version, "errors", test_id, "skip",
                              "outside the test's version range"))
            continue
        problems, texts = [], []
        try:
            with server.connect() as conn:
                _exec_all(conn, test.get("setup", {}).get(server.engine, []))
                for case in test["cases"]:
                    if not case_applies(case, server.engine, server.version):
                        continue
                    sql, want = parse_case(case["sql"])
                    try:
                        _exec_all(conn, [sql])
                        problems.append(f"{sql!r} ran without an error")
                        continue
                    except Exception as exc:
                        code, message, fields = server.error_info(exc)
                    texts.append({"sql": sql, "code": code, "message": message, **({"fields": fields} if fields else {})})
                    if "code" in case and code is not None and str(code) != str(case["code"]):
                        problems.append(f"{sql!r}: code {code}, expected {case['code']} ({message!r})")
                    got = locate(specs, server.engine, server.version, sql, code, message, fields)
                    rng = (got["start"], got["end"]) if got and "start" in got else None
                    if rng != want or (got or {}).get("rule") != case.get("rule"):
                        problems.append(f"{case['sql']!r}: located {mark(sql, rng)!r} by {(got or {}).get('rule')}"
                                        f" from {code} {message!r} {fields or ''}")
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        finally:
            _cleanup(server, test.get("cleanup", {}).get(server.engine))
        report.add(Result(server.target["id"], server.version, "errors", test_id, "fail" if problems else "pass",
                          "; ".join(problems), texts=texts or None))


def _scenario(specs: Specs, server: Server, scenario: dict) -> tuple[list[dict], list[str]]:
    """Run one error-class scenario: sessions are opened on first use (`a` by default), `{{session.<name>}}` is that
    session's id, a `background` step runs in a thread while the next steps go on (a later step of the same session
    waits for it). A step with `expect` checks the session's state afterwards (`error`: it fails with that code;
    `value`: its first value; `ok`: it succeeds); its outcome is not one of the scenario's errors. Returns the errors
    raised by the other steps (session, sql, code, message, fields) and problems of the scenario itself."""
    import threading
    import time

    sessions, ids, errors, problems = {}, {}, [], []
    running: dict[str, threading.Thread] = {}
    id_query = specs.get("engine", server.engine).get("identification", {}).get("session_id_query")
    users = scenario.get("users", {})

    def session(name):
        if name not in sessions:
            login = users.get(name, {})
            sessions[name] = server.connect(user=login.get("user"), password=login.get("password"))
            if id_query:
                with sessions[name].cursor() as cur:
                    cur.execute(id_query)
                    ids[name] = cur.fetchone()[0]
        return sessions[name]

    def execute(name, sql):
        """(first value or None, error dict or None)"""
        try:
            with session(name).cursor() as cur:
                cur.execute(sql)
                try:
                    rows = cur.fetchall()
                except Exception:  # noqa: BLE001 - no result set
                    rows = None
            return (rows[0][0] if rows else None), None
        except Exception as exc:  # noqa: BLE001 - the errors are what the scenario is about
            code, message, fields = server.error_info(exc)
            return None, {"session": name, "sql": sql, "code": code, "message": message, "fields": fields}

    def run(name, sql):
        _value, err = execute(name, sql)
        if err:
            errors.append(err)

    def check(name, sql, expect):
        value, err = execute(name, sql)
        if "error" in expect:
            if err is None:
                problems.append(f"{sql!r} ran, expected error {expect['error']}")
            elif err["code"] is not None and str(err["code"]) != str(expect["error"]):
                problems.append(f"{sql!r} failed with {err['code']} {err['message']!r}, expected {expect['error']}")
        elif err is not None:
            problems.append(f"{sql!r} failed with {err['code']} {err['message']!r}, expected it to succeed")
        elif "value" in expect and str(value) != str(expect["value"]):
            problems.append(f"{sql!r} gave {value!r}, expected {expect['value']!r}")

    try:
        for step in scenario["steps"]:
            name = step.get("session", "a")
            if name in running:  # one statement at a time per session
                running.pop(name).join(60)
            try:
                session(name)
            except Exception as exc:  # noqa: BLE001 - a login that fails is an error of the scenario
                code, message, fields = server.error_info(exc)
                errors.append({"session": name, "sql": "(connect)", "code": code, "message": message, "fields": fields})
                continue
            if "sql" not in step:
                continue
            sql = re.sub(r"\{\{session\.([a-z])\}\}", lambda m: str(session(m.group(1)) and ids[m.group(1)]), step["sql"])
            if step.get("background"):
                th = threading.Thread(target=run, args=(name, sql), daemon=True)
                th.start()
                running[name] = th
                time.sleep(step.get("wait_seconds", 1.5))  # let the statement start (and block) first
            elif "expect" in step:
                check(name, sql, step["expect"])
            else:
                run(name, sql)
        for th in running.values():
            th.join(60)
            if th.is_alive():
                problems.append("a background step did not finish within 60 s")
    finally:
        for conn in sessions.values():
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - a killed session
                pass
    return errors, problems


def run_error_classes(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Error class tests (tests/error-classes): each scenario provokes an error on the server, which must come with one
    of the expected codes and be classified as the scenario's class by errors/<engine>.yaml (README, "Server errors").
    A scenario whose errors carry no code checked nothing: the result is a skip when the driver gives no codes at all
    (SQLite before Python 3.11), else a failure."""
    from .errorcodes import classify
    from .errors import case_applies

    for test_id, test in sorted(specs.docs["error-classes-test"].items()):
        if not selected(only, "error-classes", test_id) or server.engine not in test["engines"]:
            continue
        problems, texts, unchecked, checked = [], [], [], 0
        _cleanup(server, test.get("cleanup", {}).get(server.engine))  # leftovers of an interrupted run
        try:
            with server.connect() as conn:
                _exec_all(conn, test.get("setup", {}).get(server.engine, []))
            for sc in test["scenarios"]:
                if not case_applies(sc, server.engine, server.version):
                    continue
                if sc.get("setup"):
                    with server.connect() as conn:
                        _exec_all(conn, sc["setup"])
                errors, own = _scenario(specs, server, sc)
                problems += [f"{sc['id']}: {p}" for p in own]
                if not errors:
                    problems.append(f"{sc['id']}: no step failed")
                want = sc["code"] if isinstance(sc["code"], list) else [sc["code"]]
                if errors and all(e["code"] is None for e in errors):
                    unchecked.append(sc["id"])
                for e in errors:
                    texts.append({"scenario": sc["id"], "code": e["code"], "message": e["message"],
                                  **({"fields": e["fields"]} if e.get("fields") else {})})
                    if e["code"] is None:
                        continue
                    checked += 1
                    if str(e["code"]) not in {str(w) for w in want}:
                        problems.append(f"{sc['id']}: {e['sql']!r} failed with {e['code']} {e['message']!r}, expected {want}")
                        continue
                    got = classify(specs, server.engine, server.version, e["code"], e["message"], e.get("fields"))
                    if got["class"] != sc["class"] or got.get("retry") != sc.get("retry"):
                        problems.append(f"{sc['id']}: {e['code']} classified {got['class']} retry {got.get('retry')}, "
                                        f"expected {sc['class']} retry {sc.get('retry')}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        finally:
            _cleanup(server, test.get("cleanup", {}).get(server.engine))
        if unchecked and not checked and not problems:
            report.add(Result(server.target["id"], server.version, "error-classes", test_id, "skip",
                              "the driver gives no error codes: nothing classified", texts=texts or None))
            continue
        problems += [f"{sid}: no error carried a code, nothing was checked" for sid in unchecked]
        report.add(Result(server.target["id"], server.version, "error-classes", test_id, "fail" if problems else "pass",
                          "; ".join(problems), texts=texts or None))


def run_statements(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Statement classification tests (tests/statements): each statement gets the expected class and rule (each
    statement of a batch: `statements`), and where it runs, the server shows the rule's facts: a result set or none
    (`rows`), and inside a transaction (the file's `begin`) with a marker row written before it, after ROLLBACK the
    marker is gone (transactional, non-transactional) or kept (implicit-commit), or the statement fails inside and
    succeeds outside the transaction (not-allowed); `effect` counts what the statement made: more than 0 before
    ROLLBACK, 0 after it for a transactional statement (README, "Statement classification")."""
    from .errors import case_applies
    from .statements import classify, classify_unit

    for test_id, test in sorted(specs.docs.get("statements-test", {}).items()):
        if not selected(only, "statements", test_id) or server.engine not in test["engines"]:
            continue
        problems = []
        begin = test.get("begin", {}).get(server.engine)
        marker = test.get("marker", {}).get(server.engine)
        _cleanup(server, test.get("cleanup", {}).get(server.engine))
        try:
            with server.connect() as conn:
                _exec_all(conn, test.get("setup", {}).get(server.engine, []))
            for case in test["cases"]:
                if not case_applies(case, server.engine, server.version):
                    continue
                sql = case["sql"]
                got = classify(specs, server.engine, server.version, sql)
                if (got or {}).get("class") != case.get("class") or (got or {}).get("rule") != case.get("rule"):
                    problems.append(f"{sql!r}: classified {(got or {}).get('class')} by {(got or {}).get('rule')}, "
                                    f"expected {case.get('class')} by {case.get('rule')}")
                    continue
                parts = None
                if "statements" in case:
                    parts = [u["statement"] for u in classify_unit(specs, server.engine, server.version, sql)]
                    want = [s and (s["class"], s["rule"]) for s in case["statements"]]
                    if [p and (p["class"], p["rule"]) for p in parts] != want:
                        problems.append(f"{sql!r}: statements {[p and p['rule'] for p in parts]}, expected "
                                        f"{[w and w[1] for w in want]}")
                        continue
                if not got or not case.get("run", True):
                    continue
                try:
                    problems += [f"{sql!r}: {p}" for p in _statement_facts(server, case, got, parts, begin, marker,
                                                                         test.get("reads_own_writes", True))]
                except Exception as exc:  # noqa: BLE001 - setup, marker or effect query
                    problems.append(f"{sql!r}: {type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        finally:
            _cleanup(server, test.get("cleanup", {}).get(server.engine))
        report.add(Result(server.target["id"], server.version, "statements", test_id, "fail" if problems else "pass",
                          "; ".join(problems)))


def _run_statement(conn, sql: str) -> tuple[str | None, bool]:
    """(error text or None, whether any result set came back)."""
    sets = False
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            while True:
                if cur.description is not None:
                    sets = True
                    cur.fetchall()
                nextset = getattr(cur, "nextset", None)
                if not nextset or not nextset():
                    break
    except Exception as exc:  # noqa: BLE001 - compared with the facts
        return f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}", sets
    return None, sets


def _count(conn, query: str) -> int:
    """An effect query's count; a query that fails (its object does not exist) counts 0."""
    try:
        with conn.cursor() as cur:
            cur.execute(query)
            return int(cur.fetchone()[0])
    except Exception:  # noqa: BLE001
        return 0


def _statement_facts(server: Server, case: dict, got: dict, parts: list | None, begin: str | None,
                     marker: dict | None, reads_own_writes: bool = True) -> list[str]:
    problems = []
    tx = got.get("transaction")
    wrap = begin and marker and tx in ("transactional", "non-transactional", "implicit-commit", "not-allowed") \
        and case.get("transaction", True) and parts is None
    rows = got.get("rows")
    if parts is not None:  # a batch: a result set if any statement returns one
        facts = [p.get("rows") if p else None for p in parts]
        rows = "yes" if "yes" in facts else "no" if facts and all(f == "no" for f in facts) else None
    effect, gone = case.get("effect"), case.get("effect_gone")
    with server.connect() as conn:
        try:
            if case.get("setup"):
                _exec_all(conn, case["setup"])
            if wrap:
                _exec_all(conn, [marker["clear"], begin, marker["write"]])
            error, sets = _run_statement(conn, case["sql"])
            if tx == "not-allowed" and wrap:
                if error is None:
                    problems.append("ran inside a transaction, expected an error (not-allowed)")
                _rollback(conn)
                outside, _ = _run_statement(conn, case["sql"])
                if outside:
                    problems.append(f"failed outside a transaction as well: {outside}")
                return problems
            if error and not case.get("error"):
                problems.append(f"failed: {error}")
            elif case.get("error") and not error:
                problems.append("succeeded, expected an error (error: true)")
            elif not error and rows in ("yes", "no") and sets != (rows == "yes"):
                problems.append(f"result set {sets}, expected rows: {rows}")
            if wrap and error is None and (effect or gone) and reads_own_writes:  # it did something: seen by its session
                if effect and _count(conn, effect) == 0:
                    problems.append("its effect query counts 0 right after it: the statement changed nothing")
                if gone and _count(conn, gone) != 0:
                    problems.append("its effect_gone query counts more than 0 right after it: nothing was removed")
            if wrap:
                _rollback(conn)
                with server.connect() as other:  # the session may hold table locks
                    kept = _count(other, marker["count"])
                    n = None
                    if error is None and (effect or gone):
                        on = conn if case.get("effect_session") else other
                        n = _count(on, effect) if effect else 0 if _count(on, gone) else 1
                if tx == "implicit-commit" and kept != 1:
                    problems.append("the marker written before it was rolled back: no implicit commit")
                if tx in ("transactional", "non-transactional") and kept != 0:
                    problems.append("the marker written before it survived ROLLBACK: an implicit commit")
                if n is not None:
                    if tx == "transactional" and n != 0:
                        problems.append("its effect survived ROLLBACK, expected transactional")
                    if tx in ("non-transactional", "implicit-commit") and n == 0:
                        problems.append(f"its effect was rolled back, expected {tx}")
        finally:
            if case.get("cleanup"):
                for stmt in case["cleanup"]:
                    try:
                        _exec_all(conn, [stmt])
                    except Exception:  # noqa: BLE001
                        pass
    return problems


def _rollback(conn):
    try:
        _exec_all(conn, ["ROLLBACK"])
    except Exception:  # noqa: BLE001 - no transaction open any more
        pass


def _prepare(conn, engine: str, text: str, lexer):
    """Prepare a statement with placeholders without running it (highlight tests, run: prepare)."""
    with conn.cursor() as cur:
        if engine in ("mysql", "mariadb"):
            cur.execute("PREPARE dbspecs_h FROM '" + text.replace("\\", "\\\\").replace("'", "''") + "'")
            cur.execute("DEALLOCATE PREPARE dbspecs_h")
        elif engine == "postgresql":
            cur.execute("PREPARE dbspecs_h AS " + text)
            cur.execute("DEALLOCATE dbspecs_h")
        elif engine == "sqlite":
            params = [text[t.start:t.end] for t in lexer.tokens(text) if t.kind == "parameter"]
            named = {p[1:]: None for p in params if p[0] in ":@$"}
            cur.execute(text, named if named else [None] * len(params))
        else:
            raise ValueError(f"no prepare for {engine}")


def run_highlight(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """Highlight tests (tests/highlight): the classes at the server's version (README, "Highlighting"), and the script
    runs on the server unit by unit as a client sends it (client commands not sent, an unfinished tail must fail)."""
    from .highlight import case_settings, check_case
    from .lexer import split

    for test_id, test in sorted(specs.docs["highlight"].items()):
        if not selected(only, "highlight", test_id) or server.engine not in test["engines"]:
            continue
        if not in_range(server.version, test.get("versions", {}).get(server.engine, {})):
            report.add(Result(server.target["id"], server.version, "highlight", test_id, "skip",
                              "outside the test's version range"))
            continue
        session = test.get("session", {}).get(server.engine, {})
        problems, _ = check_case(specs, test, server.engine, server.version)
        script = test["script"]
        mode = test.get("run", "execute")
        if mode == "none":
            report.add(Result(server.target["id"], server.version, "highlight", test_id, "fail" if problems else "pass",
                              "; ".join(problems) or "classes only (run: none)"))
            continue
        try:
            with server.connect() as conn:
                _exec_all(conn, session.get("statements", []))
                _exec_all(conn, test.get("setup", {}).get(server.engine, []))
                lexer = lexer_for(specs, server.engine, server.version, case_settings(test, server.engine))
                for n, u in enumerate(split(lexer, script), 1):
                    if u.kind == "client-command":
                        continue
                    text = script[u.start:u.end]
                    try:
                        if mode == "prepare":
                            _prepare(conn, server.engine, text, lexer)
                        else:
                            _exec_all(conn, [text] * (u.repeat or 1))
                    except Exception as exc:
                        if mode == "reject":
                            continue
                        if u.complete:
                            problems.append(f"unit {n} failed: {str(exc).splitlines()[0]}")
                        break
                    if mode == "reject":
                        problems.append(f"unit {n} should fail but the server ran it")
                        continue
                    if not u.complete:
                        problems.append(f"unit {n} is unfinished but the server ran it")
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        finally:
            _cleanup(server, test.get("cleanup", {}).get(server.engine))
        report.add(Result(server.target["id"], server.version, "highlight", test_id, "fail" if problems else "pass",
                          "; ".join(problems)))

def run_tests(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    for test_id, test in sorted(specs.docs["test"].items()):
        if not selected(only, "test", test_id):
            continue
        if server.engine not in test["engines"]:
            continue
        if not in_range(server.version, test.get("versions", {}).get(server.engine, {})):
            report.add(Result(server.target["id"], server.version, "test", test_id, "skip",
                              "outside the test's version range"))
            continue
        gap = _missing_variant(specs, test, server)
        if gap:  # a documented gap (query without variant / operation not available), not a failure
            report.add(Result(server.target["id"], server.version, "test", test_id, "skip", gap))
            continue
        problems: list[str] = []
        try:
            with server.connect() as conn:
                _exec_all(conn, _statements(test.get("setup", {}).get(server.engine), server.version))
                for step in test["steps"]:
                    if "engines" in step and not (server.engine in step["engines"]
                                                  and in_range(server.version, step["engines"][server.engine])):
                        continue
                    if "background" in step:
                        if server.engine in step["background"]:
                            bg = _Background(specs, server, step["background"][server.engine])
                            server.background = {"session_id": bg.session_id, "obj": bg}
                        continue
                    if "await_background" in step:
                        spec = step["await_background"]
                        bg = (getattr(server, "background", None) or {}).get("obj")
                        if bg is None:
                            continue
                        took = bg.wait(spec["within_seconds"] + 5)
                        if took > spec["within_seconds"]:
                            problems.append(f"background statement still ran after {spec['within_seconds']}s")
                        if spec.get("expect_error") and not bg.error:
                            problems.append("background statement ended without error")
                        server.background = None
                        continue
                    params = _step_params(step, server)
                    if "roundtrip" in step:
                        label = f"roundtrip {step['roundtrip']['operation']}"
                        problems += [f"{label}: {p}" for p in _roundtrip(specs, server, conn, step["roundtrip"])]
                        continue
                    if step.get("expect", {}).get("error"):
                        label = step.get("operation") or step.get("query") or "sql"
                        if "sql" in step and server.engine not in step["sql"]:
                            continue
                        if "query" in step and not variant_for(specs.get("query", step["query"]), server.engine,
                                                               server.version):
                            continue  # a documented gap, as for other query steps
                        pattern = step["expect"].get("error_matches")
                        try:
                            if "operation" in step:
                                _run_operation(specs, server, conn, step["operation"], params)
                            elif "query" in step:
                                _run_query(specs, server, conn, step["query"], params)
                            else:
                                with conn.cursor() as cur:
                                    cur.execute(step["sql"][server.engine])
                        except Exception as exc:  # noqa: BLE001 - the expected error
                            _rollback(conn)
                            if pattern and not re.search(pattern, str(exc), re.S):
                                problems.append(f"{label}: error {str(exc).splitlines()[0]!r} does not match /{pattern}/")
                        else:
                            problems.append(f"{label}: succeeded, expected an error (expect.error)")
                        continue
                    if "operation" in step:
                        label = step["operation"]
                        rows = _run_operation(specs, server, conn, step["operation"], params)
                    elif "sql" in step:
                        label = "sql"
                        if server.engine not in step["sql"]:
                            continue
                        with conn.cursor() as cur:
                            cur.execute(step["sql"][server.engine])
                            rows = fetch_dicts(cur) if cur.description else []
                    else:
                        label = step["query"]
                        rows, qp = _run_query(specs, server, conn, step["query"], params)
                        problems += [f"{label}: {p}" for p in qp]
                        if qp and qp[0].startswith("no variant"):
                            break
                    problems += [f"{label}: {p}" for p in _check(step.get("expect", {}), rows, server)]
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {exc}".splitlines()[0])
        finally:
            _cleanup(server, _statements(test.get("cleanup", {}).get(server.engine), server.version))
        report.add(Result(server.target["id"], server.version, "test", test_id,
                          "fail" if problems else "pass", "; ".join(problems)))


def run_syntax(specs: Specs, server: Server, report: Report, only: list[str] | None = None, cache=None):
    """Each example: grammar (for the server's exact version) and server must agree with `expect`. With a
    SyntaxCache, a stored server answer for the same statements is reused (README, "Syntax result cache")."""
    from .syncache import example_key

    for syn_id, syn in sorted(specs.docs["syntax"].items()):
        if not selected(only, "syntax", syn_id):
            continue
        if server.engine not in syn["grammars"]:
            continue
        floor = syn["grammars"][server.engine].get("since")
        if floor and not in_range(server.version, {"since": floor}):
            report.add(Result(server.target["id"], server.version, "syntax", syn_id, "skip",
                              f"grammar describes {floor}+"))
            continue
        for i, ex in examples_for(syn, server.engine, server.version):
            name = f"{syn_id}#{i}"
            problems = []
            if grammar_accepts(specs, syn_id, server.engine, server.version, ex["sql"]) != grammar_should_accept(ex["expect"], ex.get("gap")):
                problems.append(f"the {ex['gap']} gap is closed (grammar agrees)" if ex.get("gap") else "grammar disagrees")
            error = ""
            setup = (_statements(syn.get("setup", {}).get(server.engine), server.version)
                     + _statements(ex.get("setup", {}).get(server.engine), server.version))
            cleanup = _statements(syn.get("cleanup", {}).get(server.engine), server.version)
            sent = server_sql(specs, syn_id, server.engine, ex["sql"], server.version)
            # severity: warning - the statement runs, a mismatch is in its warnings
            as_warning = syn["grammars"][server.engine].get("severity") == "warning"
            key = example_key([setup, sent, cleanup] + (["SHOW WARNINGS"] if as_warning else []))
            stored = cache.get(key) if cache is not None else None
            server_error: dict = {}
            ok = None
            if stored is not None:
                ok, error, server_error = stored
            else:
                # a server that cannot start (or is not the cached version) fails the target, not this example
                getattr(server, "ensure_started", lambda: None)()
                try:
                    with server.connect() as conn:
                        _exec_all(conn, _statements(syn.get("setup", {}).get(server.engine), server.version))
                        _exec_all(conn, _statements(ex.get("setup", {}).get(server.engine), server.version))
                        try:
                            _exec_all(conn, [sent])
                            ok = True
                        except Exception as exc:
                            ok, error = False, f"{exc}".splitlines()[0]
                            server_error = _server_error(server, exc)
                            if as_warning:
                                raise RuntimeError(f"the statement fails, the spec says warning: {error}") from exc
                        if as_warning and (warning := _first_warning(conn)):
                            ok, error, server_error = False, f"warning {warning['code']}: {warning['message']}", warning
                except Exception as exc:
                    problems.append(f"{'setup failed: ' if ok is None else ''}{exc}")
                    ok = None
                finally:
                    _cleanup(server, cleanup)
                if ok is False and cache is not None and not _alive(server):
                    problems.append("server unreachable after the statement (not cached)")
                    ok = None
                elif ok is not None and cache is not None:
                    cache.put(key, ok, error, server_error)
            if ok is not None and ok != server_should_accept(ex["expect"]):
                problems.append(f"server {'accepts' if ok else 'rejects'}" + (f" ({error})" if error else ""))
            elif ok is False:
                problems += _error_class_problems(specs, server, ex, server_error, error, as_warning)
            detail = "; ".join(problems)
            if detail:
                detail = f"expect={ex['expect']}: {detail}{' (cached answer)' if stored is not None else ''} - {ex['sql']}"
            if not detail and ex.get("gap"):
                detail = f"known {ex['gap']} gap - {ex['sql']}"
            report.add(Result(server.target["id"], server.version, "syntax", name,
                              "fail" if problems else ("gap" if ex.get("gap") else "pass"), detail,
                              cached=True if stored is not None else None))


def _first_warning(conn) -> dict | None:
    """{code, message} of the first warning (not note) of the last statement; MySQL wire protocol only."""
    with conn.cursor() as cur:
        cur.execute("SHOW WARNINGS")
        for level, code, message in cur.fetchall():
            if level != "Note":
                return {"code": code, "message": str(message).strip()}
    return None


def _server_error(server: Server, exc: Exception) -> dict:
    """{code, message} of a rejection as the server sent it (Server.error_info); {} when the driver error has
    neither (a lost connection)."""
    try:
        code, message, _ = server.error_info(exc)
    except Exception:
        return {}
    out = {}
    if code is not None:
        out["code"] = code
    if message:
        out["message"] = str(message).strip()
    return out


def _error_class_problems(specs: Specs, server: Server, ex: dict, server_error: dict, error: str,
                          as_warning: bool = False) -> list[str]:
    """The kind of a rejection (README, "Syntax examples"): `semantic-error` needs an error that is not of the
    engine's `syntax` class (errors/<engine>.yaml), a loose gap a syntax error - otherwise the example's expectation
    or the gap's direction is wrong. `invalid` without a gap stays binary: parse-time restrictions (a missing alias,
    a qualified name where none is allowed) are invalid SQL without being reported as syntax errors. With `severity: warning` it needs the class too: any other
    warning is about a well-formed text."""
    from .errorcodes import classify

    if not server_error:
        return []
    code = server_error.get("code")
    if code is None and server.engine == "sqlite":
        code = 1  # workers before Python 3.11 send no result code; a statement's own errors are SQLITE_ERROR
    syntax_error = classify(specs, server.engine, server.version, code,
                            server_error.get("message", ""))["class"] == "syntax"
    if ex["expect"] == "semantic-error" and syntax_error:
        return [f"the server reports a syntax error ({error})"]
    if ex.get("gap") == "loose" and not syntax_error:
        return [f"loose gap, but the server error is not a syntax error ({error})"]
    if ex["expect"] == "invalid" and as_warning and not syntax_error:
        return [f"the warning is not a syntax error, so the text is well-formed ({error})"]
    return []


def _alive(server: Server) -> bool:
    """A rejection is stored only when the server still takes a new connection afterwards: a lost connection, a
    crash or a dead SQLite worker must not become a cached "rejected" answer."""
    try:
        with server.connect():
            return True
    except Exception:
        return False


def run_keywords(specs: Specs, server: Server, report: Report):
    """The stored keyword file for this exact version must still match the server."""
    from . import keywords as kw

    stored = kw.stored_files().get(server.engine, {}).get(server.version)
    if stored is None:
        report.add(Result(server.target["id"], server.version, "keywords", server.engine, "observed",
                          f"no keywords/{server.engine}/{server.version}.yaml - run `dbspecs keywords --target {server.target['id']}`"))
        return
    try:
        problems = kw.compare(stored, kw.generate(specs, server))
    except Exception as exc:
        problems = [f"{type(exc).__name__}: {exc}".splitlines()[0]]
    report.add(Result(server.target["id"], server.version, "keywords", server.engine,
                      "fail" if problems else "pass", "; ".join(problems)))


def run_types(specs: Specs, server: Server, report: Report):
    """The stored type list for this exact version must still match the server."""
    from . import types as ty

    if server.engine not in ty.PROBES or server.engine not in specs.docs["types"]:
        return
    stored = ty.stored_lists(specs).get(server.engine, {}).get(server.version)
    if stored is None:
        report.add(Result(server.target["id"], server.version, "types", server.engine, "observed",
                          f"no type-lists/{server.engine}/{server.version}.yaml - run `dbspecs types --target {server.target['id']}`"))
        return
    try:
        problems = ty.compare(stored, ty.generate(specs, server))
    except Exception as exc:
        problems = [f"{type(exc).__name__}: {exc}".splitlines()[0]]
    report.add(Result(server.target["id"], server.version, "types", server.engine,
                      "fail" if problems else "pass", "; ".join(problems)))


def run_objects(specs: Specs, server: Server, report: Report):
    """The stored list of system objects for this exact version must still match the server."""
    from . import objects as ob

    if server.engine not in ob.GENERATORS:
        return
    stored = ob.stored_lists(specs).get(server.engine, {}).get(server.version)
    if stored is None:
        report.add(Result(server.target["id"], server.version, "objects", server.engine, "observed",
                          f"no object-lists/{server.engine}/{server.version}.yaml - run `dbspecs objects --target {server.target['id']}`"))
        return
    try:
        problems = ob.compare(stored, ob.generate(server))
    except Exception as exc:
        problems = [f"{type(exc).__name__}: {exc}".splitlines()[0]]
    report.add(Result(server.target["id"], server.version, "objects", server.engine,
                      "fail" if problems else "pass", "; ".join(problems)))


def run_functions(specs: Specs, server: Server, report: Report, only: list[str] | None = None):
    """The stored function list for this exact version must still match the server; the curated forms' examples
    run (`--only functions:<engine>.forms` runs only those)."""
    from . import functions as fn

    if server.engine not in fn.GENERATORS:
        return
    if selected(only, "functions", server.engine):
        _run_function_list(specs, server, report)
    if selected(only, "functions", f"{server.engine}.forms"):
        _run_function_forms(specs, server, report)


def _run_function_list(specs: Specs, server: Server, report: Report):
    from . import functions as fn

    stored = fn.stored_lists(specs).get(server.engine, {}).get(server.version)
    if stored is None:
        report.add(Result(server.target["id"], server.version, "functions", server.engine, "observed",
                          f"no function-lists/{server.engine}/{server.version}.yaml - run `dbspecs functions --target {server.target['id']}`"))
        return
    try:
        problems = fn.compare(stored, fn.generate(specs, server))
    except Exception as exc:
        problems = [f"{type(exc).__name__}: {exc}".splitlines()[0]]
    report.add(Result(server.target["id"], server.version, "functions", server.engine,
                      "fail" if problems else "pass", "; ".join(problems)))


def _run_function_forms(specs: Specs, server: Server, report: Report):
    """The curated forms (README, "Functions", "Forms"): every example in force runs, and every value of a keyword
    parameter with a probe."""
    from . import functions as fn

    examples = fn.form_examples(specs, server.engine, server.version)
    if not examples:
        return
    problems = []
    with server.connect() as conn:
        for text, statements in examples:
            failed = False
            for sql in statements:  # after a failure the rest still runs (cleanup), its errors are not reported
                try:
                    _exec_all(conn, [sql])
                except Exception as exc:
                    if not failed:
                        problems.append(f"{text}: {sql!r} failed: {str(exc).splitlines()[0]}")
                    failed = True
        for text, value, sql in fn.form_probes(specs, server.engine, server.version):
            try:
                _exec_all(conn, [sql])
            except Exception as exc:
                problems.append(f"{text}: value {value} ({sql!r}) failed: {str(exc).splitlines()[0]}")
    report.add(Result(server.target["id"], server.version, "functions", f"{server.engine}.forms",
                      "fail" if problems else "pass", "; ".join(problems)))


def report_json(report: Report) -> dict:
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "results": [r.as_dict() for r in report.results],
    }


def run_inventory(specs: Specs, server: Server, report: Report):
    """Engines with an inventory need one for every tested version (new version = new items)."""
    from .inventory import stored
    versions = stored().get(server.engine)
    if versions is None:
        return
    if server.version in versions:
        report.add(Result(server.target["id"], server.version, "inventory", server.engine, "pass"))
    else:
        report.add(Result(server.target["id"], server.version, "inventory", server.engine, "observed",
                          f"no inventory/{server.engine}/{server.version}.yaml (have {', '.join(versions)}) - run "
                          f"`dbspecs inventory --target {server.target['id']}` and classify new items in scope/"))


def run_error_codes(specs: Specs, server: Server, report: Report):
    """An error list for every tested version (README, "Server errors"); SQL Server's is compared with sys.messages."""
    from .errorcodes import SERVER_ENGINES, _inventory_commit, compare, generate_from_server, stored_lists

    versions = stored_lists(specs).get(server.engine)
    if versions is None:
        return
    stored = versions.get(server.version)
    if stored is None and server.engine not in SERVER_ENGINES:
        try:
            _inventory_commit(server.engine, server.version)
        except (OSError, StopIteration):
            report.add(Result(server.target["id"], server.version, "error-codes", server.engine, "skip",
                              "no sources for this version (no inventory with a build commit)"))
            return
    if stored is None:
        report.add(Result(server.target["id"], server.version, "error-codes", server.engine, "observed",
                          f"no error-lists/{server.engine}/{server.version}.yaml - run `dbspecs error-codes --target "
                          f"{server.target['id']}`"))
        return
    problems = compare(stored, generate_from_server(server)) if server.engine in SERVER_ENGINES else []
    report.add(Result(server.target["id"], server.version, "error-codes", server.engine, "fail" if problems else "pass",
                      "; ".join(problems)))


TYPE_FLAGS = {"mysql": {"UNSIGNED": 32, "ZEROFILL": 64, "BINARY": 128, "BLOB": 16, "ENUM": 256, "SET": 2048}}


def run_protocol(specs: Specs, server: Server, report: Report):
    """Every protocol profile with a type_probe: wire type code, type flags and binary charset per column."""
    eng = specs.get("engine", server.engine)
    for prof in eng["protocols"]:
        probe = prof.get("type_probe")
        if not probe:
            continue
        mapping = {}
        for m in prof["type_mapping"]:
            if in_range(server.version, m):
                mapping[m["type"]] = m
        name = f"{prof['id']}.type-mapping"
        problems = []
        try:
            with server.connect() as conn:
                _exec_all(conn, _statements(probe["setup"], server.version))
                with conn.cursor() as cur:
                    cur.execute(probe["query"])
                    cur.fetchall()
                    fields = getattr(getattr(cur, "_result", None), "fields", None)  # pymysql: flags + charsetnr
                    cols = [(f.name, f.type_code, f.flags, f.charsetnr) for f in fields] if fields else \
                           [(d[0], d[1], None, None) for d in cur.description]
        except Exception as exc:
            report.add(Result(server.target["id"], server.version, "protocol", name, "fail", f"probe failed: {exc}"))
            continue
        finally:
            _cleanup(server, probe.get("cleanup", []))
        # a column may name alternatives (mva|uint_set): the first type mapped for this version
        columns = {c: next((t for t in spec.split("|") if t in mapping), spec.split("|")[0])
                   for c, spec in probe["columns"].items()}
        flagbits = TYPE_FLAGS.get(prof["id"], {})
        seen = {c[0] for c in cols}
        for col, etype in columns.items():
            if col not in seen and etype in mapping:
                problems.append(f"{col}: column missing from the result")
        for col, code, flags, charsetnr in cols:
            etype = columns.get(col)
            m = mapping.get(etype)
            if m is None:
                continue
            if code != m["code"]:
                problems.append(f"{col} ({etype}): code {code}, expected {m['code']}")
            if flags is not None and flagbits:
                got = sorted(n for n, b in flagbits.items() if flags & b)
                if got != sorted(m.get("flags", [])):
                    problems.append(f"{col} ({etype}): flags {got}, expected {sorted(m.get('flags', []))}")
            if charsetnr is not None and "binary" in m and (charsetnr == 63) != m["binary"]:
                problems.append(f"{col} ({etype}): charsetnr {charsetnr}, expected binary={m['binary']}")
        report.add(Result(server.target["id"], server.version, "protocol", name,
                          "fail" if problems else "pass", "; ".join(problems)))


def identify(eng: dict, text: str) -> str | None:
    """Apply an engine's version_pattern as a consumer would: groups 1-3 = major, minor, patch (missing = 0)."""
    pattern = eng.get("identification", {}).get("version_pattern")
    m = re.search(pattern, text) if pattern else None
    if not m:
        return None
    return ".".join(str(int(g)) if g is not None else "0" for g in m.groups())


def detection_order(specs: Specs, protocol: str) -> list[str]:
    """The engines a client tries for a protocol, in order (alone on its protocol: just that engine)."""
    order = specs.get("protocol", protocol).get("detection_order")
    if order:
        return order
    return [eid for eid, eng in specs.docs["engine"].items() if protocol in {p["id"] for p in eng["protocols"]}]


def detect(specs: Specs, protocol: str, fetch) -> tuple[str, str] | None:
    """The detection algorithm of protocol.schema.json detection_order: (engine, version) or None.

    fetch(query) returns the first column of the query's first row as text, fetch(None) the handshake's version
    text; either returns None when it fails. Each distinct query runs once.
    """
    texts: dict = {}
    for eid in detection_order(specs, protocol):
        query = specs.get("engine", eid).get("identification", {}).get("version_query")
        if query not in texts:
            texts[query] = fetch(query)
        if texts[query] is not None:
            version = identify(specs.get("engine", eid), texts[query])
            if version is not None:
                return eid, version
    return None


def run_identification(specs: Specs, server: Server, report: Report):
    """Version detection as a client does it, on this server.

    identification: the engine's own version_query + version_pattern find the server's version (without a
    version_query the pattern applies to the handshake's version text; Sphinx 2.x has no VERSION()).
    detection: for every protocol of the engine, detect() over its detection_order finds this engine and version.
    """
    eng = specs.get("engine", server.engine)
    expected = ".".join(str(p) for p in (parse_version(server.version) + (0, 0, 0))[:3])
    target = server.target["id"]
    try:
        conn = server.connect()
    except Exception as exc:
        report.add(Result(target, server.version, "ident", "identification", "fail", f"connect failed: {exc}"))
        return
    seen: list[str] = []

    def fetch(query):
        try:
            if query is None:
                text = getattr(conn, "server_version", None)
            else:
                with conn.cursor() as cur:
                    cur.execute(query)
                    text = str(cur.fetchone()[0])
        except Exception as exc:
            seen.append(f"{query}: {type(exc).__name__}")
            return None
        seen.append(f"{query or 'handshake'}: {text!r}")
        return text

    with conn:
        query = eng.get("identification", {}).get("version_query")
        text = fetch(query)
        found = identify(eng, text) if text is not None else None
        if found == expected:
            report.add(Result(target, server.version, "ident", "identification", "pass", f"{text!r} -> {found}"))
        else:
            report.add(Result(target, server.version, "ident", "identification", "fail",
                              f"{seen[-1]} -> {found or 'no match'}, expected {expected}"))
        for prof in eng["protocols"]:
            seen.clear()
            # Every distinct query of the order, so consumers can replay the detection from the recorded texts.
            engines = detection_order(specs, prof["id"])
            queries = list(dict.fromkeys(
                specs.get("engine", e).get("identification", {}).get("version_query") for e in engines))
            answers = {q: fetch(q) for q in queries}
            result = detect(specs, prof["id"], answers.__getitem__)
            texts = [{"query": q, "text": answers[q]} for q in queries]
            name = f"{prof['id']}.detection"
            order = " > ".join(engines)
            if result == (server.engine, expected):
                report.add(Result(target, server.version, "ident", name, "pass", order, texts=texts))
            else:
                got = f"{result[0]} {result[1]}" if result else "nothing"
                report.add(Result(target, server.version, "ident", name, "fail",
                                  f"detected {got}, expected {server.engine} {expected} (order {order}; "
                                  f"{'; '.join(seen)})", texts=texts))
