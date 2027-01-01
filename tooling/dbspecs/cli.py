"""dbspecs command line: validate | build | test."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import sys
from pathlib import Path

from .build import build
from .connect import run_connect
from .runner import (Report, report_json, run_error_codes, run_identification, run_inventory, run_keywords, run_protocol, run_probes,
                     run_completion, run_diagnostics, run_error_classes, run_errors, run_name_roles, run_statements, run_functions, run_highlight, run_objects, run_split, run_syntax, run_tests, run_types)
from .servers import running
from .specs import ROOT, Specs, load_yaml
from .validate import validate

VERIFICATION = ROOT / "dist" / "verification.json"
VERIFICATION_DIR = ROOT / "dist" / "verification"  # latest results per target; merged into VERIFICATION
TEST_RUN = ROOT / "dist" / ".test-run.json"  # id and selection of the last `test` run, for --resume


UMASK = os.umask(0)
os.umask(UMASK)


def write_atomic(path: Path, text: str) -> None:
    """Write via a temp file in the same directory + os.replace: a failed write (disk full) keeps the old file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.chmod(tmp, 0o666 & ~UMASK)  # mkstemp creates 0600; give the file the mode a plain write would
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path) -> dict | None:
    """A stored JSON file, or None when it is missing or unreadable (e.g. truncated by a full disk)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def merge_verification() -> dict:
    """Combine the latest result file of every target (a run with --target only replaces those)."""
    import datetime as dt

    targets = {t["id"] for t in load_yaml(ROOT / "tests" / "targets.yaml")["targets"]}
    runs, results = {}, []
    for path in sorted(VERIFICATION_DIR.glob("*.json")):
        data = read_json(path)
        if data is None:
            print(f"warning: {path.relative_to(ROOT)} is not valid JSON, ignored (rerun that target)")
            continue
        if data["target"] not in targets:
            continue  # target was removed from targets.yaml
        runs[data["target"]] = {k: data[k] for k in ("engine", "version", "generated_at")}
        results += data["results"]
    merged = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "targets": runs, "results": results}
    write_atomic(VERIFICATION, json.dumps(merged, indent=2) + "\n")
    return merged


VALIDATED = ROOT / "dist" / ".validated"  # fingerprint of the tree the last successful validate saw


def tree_fingerprint() -> str:
    """Path, size and mtime of every source file validate reads (everything but dist/ and generated output)."""
    import hashlib

    h = hashlib.sha256()
    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in ("dist", ".git", ".venv") or "__pycache__" in rel.parts or rel.name == "COVERAGE.md" \
                or not path.is_file():
            continue
        st = path.stat()
        h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def validate_once(specs: Specs) -> list[str]:
    """validate, skipped when the tree is unchanged since the last successful run."""
    fingerprint = tree_fingerprint()
    if VALIDATED.is_file() and VALIDATED.read_text(encoding="utf-8").strip() == fingerprint:
        return []
    errors = validate(specs)
    if not errors:
        VALIDATED.parent.mkdir(parents=True, exist_ok=True)
        VALIDATED.write_text(fingerprint + "\n", encoding="utf-8")
    return errors


def cmd_validate(args) -> int:
    fingerprint = tree_fingerprint()
    errors = validate(Specs.load())
    for e in errors:
        print(e)
    print(f"{len(errors)} problem(s)" if errors else "ok")
    if not errors:
        VALIDATED.parent.mkdir(parents=True, exist_ok=True)
        VALIDATED.write_text(fingerprint + "\n", encoding="utf-8")
    return 1 if errors else 0


def cmd_build(args) -> int:
    specs = Specs.load()
    errors = validate(specs)
    if errors:
        print("\n".join(errors))
        return 1
    out = build(specs, Path(args.out), VERIFICATION)
    print(f"wrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    return 0


MARKS = {"pass": "ok  ", "fail": "FAIL", "observed": "obs ", "skip": "skip", "gap": "gap "}


class LazyServer:
    """Stands in for a target's server while every check so far could do without it: the container starts on the
    first use beyond `target` / `engine` / `version` (a syntax run answered from the cache never starts it)."""

    def __init__(self, target: dict, run_id: str, version: str, stack):
        self.target, self.version, self._run_id, self._stack = target, version, run_id, stack
        self._server, self._failed = None, None

    @property
    def engine(self) -> str:
        return self.target["engine"]

    @property
    def started(self) -> bool:
        return self._server is not None

    def ensure_started(self):
        """Start the server once; a failed start or a version other than the cache's is raised again on every
        later use (the target fails, it is not retried per example)."""
        if self._failed is not None:
            raise self._failed
        if self._server is None:
            from .syncache import VersionMismatch

            try:
                server = self._stack.enter_context(running(self.target, run_id=self._run_id))
                if server.version != self.version:
                    raise VersionMismatch(f"server reports {server.version}, the syntax cache {self.version}: "
                                          "cache file dropped, rerun the target")
            except Exception as exc:
                self._failed = exc
                raise
            self._server = server
        return self._server

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.ensure_started(), name)


def test_target(specs: Specs, target: dict, only: list[str] | None, run_id: str,
                full: bool = False, use_cache: bool = True) -> tuple[list[str], Report]:
    """Run everything (or the --only selection) against one target; returns its output lines and results.
    Writes dist/verification/<target>.json (with the run id, for --resume): replaced on a full run, merged into on
    a --only run. A boundary target (role: boundary) runs only its boundary selection unless `full` (README,
    "Testing")."""
    import time
    from contextlib import ExitStack

    from .runner import Result, selected
    from .syncache import SyntaxCache, server_key

    lines = [f"== {target['id']} ({target.get('image') or target.get('build') or 'local Python'})"]
    report, version, started = Report(), "", time.monotonic()
    user_only = only
    if target.get("role") == "connect":  # a server with other settings (TLS): only the connection checks
        if not selected(user_only, "connect"):
            return [*lines, "   only connection checks run on it: nothing selected"], report
        only = ["connect"]
    if target.get("role") == "boundary" and not full:
        from .boundary import selection
        patterns, summary = selection(specs, target)
        lines.append(f"   {summary}")
        only = (only, patterns) if only else patterns
    cache = None
    try:
        cache = SyntaxCache(target, enabled=use_cache) if selected(only, "syntax") else None
        with ExitStack() as stack:
            if cache is not None and cache.enabled and cache.version:
                server = LazyServer(target, run_id, cache.version, stack)
            else:
                server = stack.enter_context(running(target, run_id=run_id))
            version = server.version
            lines.append(f"   server version {version}")
            run_probes(specs, server, report, only)
            run_tests(specs, server, report, only)
            run_syntax(specs, server, report, only, cache)
            run_split(specs, server, report, only)
            run_highlight(specs, server, report, only)
            run_completion(specs, server, report, only)
            run_diagnostics(specs, server, report, only)
            run_name_roles(specs, server, report, only)
            run_errors(specs, server, report, only)
            run_error_classes(specs, server, report, only)
            run_statements(specs, server, report, only)
            for kind, run in (("keywords", run_keywords), ("types", run_types), ("functions", run_functions), ("objects", run_objects),
                              ("inventory", run_inventory), ("error-codes", run_error_codes),
                              ("protocol", run_protocol), ("connect", run_connect), ("ident", run_identification)):
                if selected(only, kind):
                    run(specs, server, report, only) if kind == "functions" else run(specs, server, report)
            report.results = [r for r in report.results if selected(only, r.kind, r.id)]
            if cache is not None:
                lines.append(f"   {cache.summary()}" + ("" if getattr(server, "started", True) else "; server not started"))
            for r in report.results:
                lines.append(f"   {MARKS.get(r.outcome, r.outcome)} {r.kind:6} {r.id}" + (f"  - {r.detail}" if r.detail else ""))
    except Exception as exc:
        from .syncache import VersionMismatch

        if isinstance(exc, VersionMismatch) and cache is not None:
            cache.discard()
            report.results = [r for r in report.results if r.kind != "syntax"]  # judged for the wrong version
        lines.append(f"   FAIL could not start/connect: {exc}")
        report.add(Result(target["id"], "", "target", target["id"], "fail", str(exc)))
    if cache is not None and version and not cache.discarded:
        try:  # also after a later runner failed: the answers observed so far are kept
            cache.save(version, None if cache.key else server_key(target))
        except Exception as exc:
            lines.append(f"   warning: syntax cache not saved: {exc}")
    lines.append(f"   ({time.monotonic() - started:.0f}s)")
    path = VERIFICATION_DIR / f"{target['id']}.json"
    part = report_json(report)
    old = read_json(path) if user_only else None
    if old is not None:  # keep the stored results outside the selection
        kept = [r for r in old["results"]
                if r["kind"] != "target" and not selected(user_only, r["kind"], r["id"])]
        part["results"] = kept + part["results"]
        version = version or old.get("version", "")
    part.update({"target": target["id"], "engine": target["engine"], "version": version, "run": run_id})
    write_atomic(path, json.dumps(part, indent=2) + "\n")
    return lines, report


def expand_only(specs: Specs, only: list[str] | None) -> list[str] | None:
    """`query:<id>` / `operation:<id>` select the test cases that use a matching query or operation
    (in any step, roundtrip included): they become `test:<case>` patterns."""
    from fnmatch import fnmatchcase

    if not only:
        return only

    def refs(node, out):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("query", "operation") and isinstance(value, str):
                    out.add((key, value))
                else:
                    refs(value, out)
        elif isinstance(node, list):
            for value in node:
                refs(value, out)
        return out

    used = {case_id: refs(case.get("steps", []), set()) for case_id, case in specs.docs["test"].items()}
    out = []
    for pattern in only:
        kind, _, id_pat = pattern.partition(":")
        if kind not in ("query", "operation"):
            out.append(pattern)
            continue
        cases = sorted(c for c, r in used.items() if any(k == kind and fnmatchcase(i, id_pat or "*") for k, i in r))
        if not cases:
            raise SystemExit(f"--only {pattern}: no test case uses a matching {kind}")
        out += [f"test:{c}" for c in cases]
    return out


def cmd_test(args) -> int:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    specs = Specs.load()
    errors = validate_once(specs)
    if errors:
        print("\n".join(errors))
        return 1
    only = expand_only(specs, args.only)
    if only != args.only:
        print("--only " + " ".join(only), flush=True)
    targets = select_targets(args.target, args.extended, connect=True)
    for target in targets:  # build missing images up front, not in parallel threads
        if target.get("build"):
            from .servers import build_image
            build_image(target)
    VERIFICATION_DIR.mkdir(parents=True, exist_ok=True)
    run_id, targets = start_run(targets, only, args.extended, args.resume, args.full)
    reports = []
    pool = ThreadPoolExecutor(max_workers=max(1, args.jobs))
    try:
        futures = [pool.submit(test_target, specs, t, only, run_id, args.full, not args.no_cache) for t in targets]
        for future in as_completed(futures):
            lines, report = future.result()
            print("\n".join(lines), flush=True)
            reports.append(report)
    except KeyboardInterrupt:  # Ctrl-C: the worker threads would keep their containers until the process ends
        pool.shutdown(wait=False, cancel_futures=True)
        from .servers import remove_run_containers
        n = remove_run_containers(run_id)
        print(f"\ninterrupted: removed {n} container(s) of this run; continue with --resume", flush=True)
        raise SystemExit(130)
    pool.shutdown()
    results = [r for rep in reports for r in rep.results]
    failed = [r for r in results if r.outcome == "fail"]
    merged = merge_verification()
    if failed:
        print("\nfailed:")
        for r in failed:
            print(f"   {r.target:16} {r.kind:6} {r.id}" + (f"  - {r.detail}" if r.detail else ""))
    print(f"\n{len(results)} result(s), {len(failed)} failed "
          f"({len(merged['targets'])} targets in {VERIFICATION.relative_to(ROOT)})")
    try:
        from .coverage import write_coverage
        print(f"coverage -> {write_coverage(specs).relative_to(ROOT)}")
    except ImportError:
        pass
    return 1 if failed else 0


def start_run(targets: list[dict], only: list[str] | None, extended: bool, resume: bool,
              full: bool = False) -> tuple[str, list[dict]]:
    """Run id and the targets still to test. A new run records its id and selection in dist/.test-run.json;
    --resume continues the last run with the same selection (--only, --extended, --full) and skips the targets whose
    verification file it already wrote."""
    import datetime as dt
    import uuid

    selection = {"only": sorted(only) if only else None, "extended": bool(extended)}
    if full:  # only when set: a run recorded before --full existed still resumes
        selection["full"] = True
    if resume:
        last = read_json(TEST_RUN)
        if last is None:
            raise SystemExit(f"--resume: no earlier run recorded in {TEST_RUN.relative_to(ROOT)}; run without --resume")
        if last.get("selection") != selection:
            raise SystemExit(f"--resume: the last run (started {last.get('started_at')}) had a different selection "
                             f"{json.dumps(last.get('selection'))}, this one is {json.dumps(selection)}; "
                             "repeat its --only / --extended / --full options or run without --resume")
        run_id = last["run"]
        from .servers import remove_run_containers
        if n := remove_run_containers(run_id):  # left by the interrupted run (killed before it could clean up)
            print(f"--resume: removed {n} container(s) left by the interrupted run", flush=True)
        done = [t for t in targets if (read_json(VERIFICATION_DIR / f"{t['id']}.json") or {}).get("run") == run_id]
        if done:
            print(f"--resume: run of {last.get('started_at')}, skipping {len(done)} finished target(s): "
                  + " ".join(t["id"] for t in done), flush=True)
        else:
            print(f"--resume: run of {last.get('started_at')}, no finished targets to skip", flush=True)
        return run_id, [t for t in targets if t not in done]
    run_id = uuid.uuid4().hex
    state = {"run": run_id, "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
             "selection": selection}
    write_atomic(TEST_RUN, json.dumps(state, indent=2) + "\n")
    return run_id, targets


def select_targets(wanted: list[str] | None, extended: bool, connect: bool = False) -> list[dict]:
    """Targets by id or engine. tier: extended targets (older versions, range boundaries) only run
    with --extended or when named by id. role: connect targets only for `test` (`connect`)."""
    targets = load_yaml(ROOT / "tests" / "targets.yaml")["targets"]
    out = []
    for t in targets:
        if t.get("role") == "connect" and not connect:
            continue
        core = t.get("tier", "core") == "core"
        if wanted:
            if t["id"] in wanted or (t["engine"] in wanted and (core or extended)):
                out.append(t)
        elif core or extended:
            out.append(t)
    return out


def cmd_keywords(args) -> int:
    from .keywords import generate, write

    specs = Specs.load()
    targets = select_targets(args.target, args.extended)
    deferred = []
    for rnd in (1, 2):  # probe-only engines run last: their candidates come from the complete lists
        for target in (targets if rnd == 1 else deferred):
            with running(target) as server:
                doc = generate(specs, server)
                if rnd == 1 and doc["method"] == "probe":
                    deferred.append(target)
                    continue
                path = write(doc)
                print(f"{target['id']:16} {server.version:10} {doc['method']:12} "
                      f"reserved {len(doc['reserved']):4}  nonreserved {len(doc['nonreserved']):4}  -> {path.relative_to(ROOT)}",
                      flush=True)
    return 0


def cmd_types(args) -> int:
    from .types import PROBES, generate, write

    specs = Specs.load()
    for target in select_targets(args.target, args.extended):
        if target["engine"] not in PROBES:
            continue
        with running(target) as server:
            doc = generate(specs, server)
            path = write(doc)
            print(f"{target['id']:16} {server.version:10} {doc['method']:10} spellings {len(doc['types']):4}  "
                  f"-> {path.relative_to(ROOT)}", flush=True)
    return 0


def cmd_functions(args) -> int:
    from .functions import GENERATORS, generate, write

    specs = Specs.load()
    targets = [t for t in select_targets(args.target, args.extended) if t["engine"] in GENERATORS]
    deferred = []
    for rnd in (1, 2):  # versions without a catalogue probe the names of the newest list: they run last
        for target in (targets if rnd == 1 else deferred):
            with running(target) as server:
                doc = generate(specs, server)
                if rnd == 1 and doc["method"] == "probe" and server.engine == "sqlite":
                    deferred.append(target)
                    continue
                path = write(doc)
                specs = Specs.load()
                print(f"{target['id']:16} {server.version:10} {doc['method']:10} functions {len(doc['functions']):5}  "
                      f"-> {path.relative_to(ROOT)}", flush=True)
    return 0


def cmd_objects(args) -> int:
    from concurrent.futures import ThreadPoolExecutor

    from .objects import GENERATORS, generate, write

    selected = select_targets(args.target, args.extended)
    targets = [t for t in selected if t["engine"] in GENERATORS]
    for name in args.target or []:
        if not any(name in (t["id"], t["engine"]) for t in selected):
            print(f"error: --target {name}: no such target or engine", file=sys.stderr)
            return 2
    for engine in sorted({t["engine"] for t in selected} - set(GENERATORS)):
        print(f"{engine}: no generator for system objects (tooling/dbspecs/objects.py)", flush=True)

    def one(target):
        with running(target) as server:
            doc = generate(server)
        path = write(doc)
        print(f"{target['id']:16} {doc['version']:10} objects {len(doc['objects']):5}  -> {path.relative_to(ROOT)}", flush=True)

    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(one, targets))
    return 0


def cmd_name_roles(args) -> int:
    from .name_roles import TARGETS, generate, write

    specs = Specs.load()
    by_id = {t["id"]: t for t in load_yaml(ROOT / "tests" / "targets.yaml")["targets"]}
    for name in args.target or []:
        if name not in TARGETS and name not in TARGETS.values():
            print(f"error: --target {name}: no such engine", file=sys.stderr)
            return 2
    for engine, target in TARGETS.items():
        if args.target and not {engine, target} & set(args.target):
            continue
        with running(by_id[target]) as server:
            got = generate(specs, server)
        path = write(got["doc"])
        cases = got["doc"]["cases"]
        print(f"{target:16} {got['doc']['version']:10} names {got['names']:4}, confirmed {got['confirmed']:4}, cases {len(cases):4}  "
              f"-> {path.relative_to(ROOT)}", flush=True)
        for doubt in got["doubts"]:
            print(f"   check: {doubt}")
    return 0


def cmd_error_codes(args) -> int:
    from .errorcodes import SERVER_ENGINES, SOURCE_ENGINES, generate_from_server, generate_from_sources, write

    wanted = args.target or []
    engines = {t["engine"] for t in select_targets(wanted or None, True)}  # a target id selects its engine
    for engine in [e for e in SOURCE_ENGINES if e in engines]:
        for path in sorted((ROOT / "inventory" / engine).glob("*.yaml")):  # every inventoried version
            if path.stem == "scope":
                continue
            try:
                doc = generate_from_sources(engine, path.stem)
            except StopIteration:  # an inventory without a source commit (Sphinx 3)
                print(f"{engine:10} {path.stem:10} no sources", flush=True)
                continue
            out = write(doc)
            print(f"{engine:10} {path.stem:10} codes {len(doc['codes']):5}  -> {out.relative_to(ROOT)}", flush=True)
    for target in select_targets(wanted or None, args.extended):
        if target["engine"] not in SERVER_ENGINES:
            continue
        with running(target) as server:
            doc = generate_from_server(server)
            out = write(doc)
            print(f"{target['id']:16} {server.version:10} codes {len(doc['codes']):5}  -> {out.relative_to(ROOT)}", flush=True)
    return 0


def cmd_inventory(args) -> int:
    import re as _re

    from . import inventory as inv

    targets = select_targets(args.target, args.extended)
    for target in targets:
        if target["engine"] == "sphinx":
            from .servers import build_image, container_cli
            with running(target) as server, server.connect() as conn:
                handshake = conn.server_version
            doc_md = None
            if not server.version.startswith("2."):
                image = target.get("image") or build_image(target)
                doc_md = subprocess.run([container_cli(), "run", "--rm", image, "cat", "/opt/sphinx/doc/sphinx3.md"],
                                        check=True, capture_output=True, text=True).stdout
            doc = inv.generate_sphinx(server.version, handshake, doc_md)
            path = inv.write(doc)
            print(f"{target['id']:16} {server.version:10} {len(doc['items'])} items -> {path.relative_to(ROOT)}", flush=True)
            continue
        if target["engine"] == "sqlserver":
            with running(target) as server, server.connect() as conn:
                version = server.detect_version()
                cur = conn.cursor()
                cur.execute(inv.SQLSERVER_OBJECTS_SQL)
                objects = cur.fetchall()
                cur.execute(inv.SQLSERVER_TYPES_SQL)
                types = cur.fetchall()
                cur.execute(inv.SQLSERVER_CONFIG_SQL)
                configs = cur.fetchall()
                lists = {}
                for label, sql in inv.SQLSERVER_LISTS.items():
                    try:
                        cur.execute(sql)
                        lists[label] = cur.fetchall()
                    except Exception:  # noqa: BLE001 - view missing in older versions
                        pass
                ref = inv.msdocs_ref(version)
                functions = inv.probe_sqlserver_functions(cur, inv.msdocs_function_candidates(ref))
            doc = inv.generate_sqlserver(version, objects, types, configs, functions, lists)
            path = inv.write(doc)
            print(f"{target['id']:16} {version:10} {len(doc['items'])} items -> {path.relative_to(ROOT)}", flush=True)
            continue
        if target["engine"] == "sqlite":
            with running(target) as server, server.connect() as conn:
                version = server.detect_version()
                cur = conn.cursor()
                try:
                    cur.execute(inv.SQLITE_FUNCTIONS_SQL)
                    functions = cur.fetchall()
                    cur.execute(inv.SQLITE_PRAGMAS_SQL)
                    pragmas = cur.fetchall()
                    cur.execute(inv.SQLITE_MODULES_SQL)
                    modules = cur.fetchall()
                except Exception:  # noqa: BLE001 - before 3.30
                    functions = pragmas = modules = None
                cur.execute(inv.SQLITE_COLLATIONS_SQL)
                collations = cur.fetchall()
            build = target.get("image") or "local Python"
            doc = inv.generate_sqlite(version, functions, pragmas, modules, collations, build)
            path = inv.write(doc)
            print(f"{target['id']:16} {version:10} {len(doc['items'])} items -> {path.relative_to(ROOT)}", flush=True)
            continue
        if target["engine"] == "postgresql":
            with running(target) as server, server.connect() as conn, conn.cursor() as cur:
                version = server.detect_version()
                cur.execute(inv.POSTGRES_FUNCTIONS_SQL)
                functions = cur.fetchall()
                cur.execute(inv.POSTGRES_TYPES_SQL)
                types = cur.fetchall()
                cur.execute(inv.POSTGRES_OPERATORS_SQL)
                operators = cur.fetchall()
            doc = inv.generate_postgresql(version, functions, types, operators)
            path = inv.write(doc)
            print(f"{target['id']:16} {version:10} {len(doc['items'])} items -> {path.relative_to(ROOT)}", flush=True)
            continue
        if target["engine"] in ("mysql", "mariadb"):
            with running(target) as server, server.connect() as conn, conn.cursor() as cur:
                version = server.detect_version()
                cur.execute(inv.HELP_CATEGORIES_SQL)
                cats = cur.fetchall()
                cur.execute(inv.HELP_TOPICS_SQL)
                topics = cur.fetchall()
                cur.execute(inv.PRIVILEGES_SQL)
                privileges = cur.fetchall()
                plugins = []
                if target["engine"] == "mariadb":
                    cur.execute(inv.PLUGINS_SQL)
                    plugins = list(cur.fetchall())
                    for name, decl in inv.MARIADB_BUILTIN_TYPES:  # resolved by name, neither keyword nor plugin
                        try:
                            cur.execute(f"CREATE TEMPORARY TABLE dbspecs_type_probe (c {decl})")
                            cur.execute("DROP TEMPORARY TABLE dbspecs_type_probe")
                            plugins.append((name, "DATA TYPE"))
                        except Exception:  # noqa: BLE001 - type not in this version
                            pass
            doc = inv.generate_mysql(version, cats, topics, privileges, engine=target["engine"], plugins=plugins)
            path = inv.write(doc)
            print(f"{target['id']:16} {version:10} {len(doc['items'])} items -> {path.relative_to(ROOT)}", flush=True)
            continue
        if target["engine"] != "manticore":
            print(f"{target['id']}: no inventory generator for {target['engine']} yet", file=sys.stderr)
            continue
        with running(target) as server, server.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            raw = cur.fetchone()[0]
            buddy = None
            try:
                cur.execute("SHOW VERSION")
                for row in cur.fetchall():
                    if str(row[0]).lower() == "buddy":
                        bm = _re.search(r"-([0-9a-f]{7,})\s*$", str(row[1]))  # buddy v4.4.11+26111914-73139908
                        buddy = bm.group(1) if bm else None
            except Exception:  # noqa: BLE001 - older servers without SHOW VERSION
                pass
        m = _re.match(r"^\S+ ([0-9a-f]+)@", raw)
        if not m:
            print(f"{target['id']}: no commit in VERSION() {raw!r}", file=sys.stderr)
            return 1
        doc = inv.generate_manticore(server.version, m.group(1), buddy)
        path = inv.write(doc)
        kinds = {}
        for it in doc["items"]:
            kinds[it["kind"]] = kinds.get(it["kind"], 0) + 1
        print(f"{target['id']:16} {server.version:10} {kinds} -> {path.relative_to(ROOT)}", flush=True)
    return 0


def cmd_inventory_diff(args) -> int:
    from . import inventory as inv

    docs = inv.stored().get(args.engine, {})
    missing = [v for v in (args.old, args.new) if v not in docs]
    if missing:
        print(f"no inventory for {args.engine} {', '.join(missing)} (have {', '.join(docs) or '-'})", file=sys.stderr)
        return 1
    old = {i["id"] for i in docs[args.old]["items"]}
    new = {i["id"] for i in docs[args.new]["items"]}
    kinds = None if args.all else ("keyword", "grammar", "plugin")
    by_id = {i["id"]: i for d in (docs[args.old], docs[args.new]) for i in d["items"]}
    for sign, ids in (("+", sorted(new - old)), ("-", sorted(old - new))):
        for i in ids:
            if kinds is None or by_id[i]["kind"] in kinds:
                print(f"{sign} {i}")
    return 0


def cmd_coverage(args) -> int:
    from .coverage import write_coverage

    specs = Specs.load()
    errors = validate(specs)
    if errors:
        print("\n".join(errors))
        return 1
    md = write_coverage(specs)
    print(f"wrote {md.relative_to(ROOT)} and dist/coverage.html")
    return 0


def cmd_show(args) -> int:
    from .show import ShowError, render_text, resolve

    try:
        sql = args.sql
        if args.file:
            sql = Path(args.file).read_text(encoding="utf-8")
        settings = {}
        for item in args.setting or []:
            name, sep, value = item.partition("=")
            if not sep:
                raise ShowError(f"--setting {item!r}: expected NAME=VALUE")
            settings[name] = value
        params = None
        for item in args.param or []:
            name, sep, value = item.partition("=")
            if not sep:
                raise ShowError(f"--param {item!r}: expected NAME=VALUE")
            params = (params or {}) | {name: value}
        rows = json.loads(Path(args.rows).read_text(encoding="utf-8")) if args.rows else None
        res = resolve(Specs.load(), args.kind, args.id, args.engine, args.version, sql, settings, params, rows)
    except ShowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else render_text(res))
    if res["kind"] == "query" and res.get("variant", True) is None:
        return 3  # no variant for this engine/version
    return 0


SHOW_HELP = """\
kinds:
  list [KIND]                 ids and titles (all kinds, or one)
  profile                     everything for --engine/--version at a glance
  connection                  what --engine/--version offers and takes while a client connects: authentication, TLS,
                              parameters (README, "Connecting")
  capability ID               feature status (resolved with --engine/--version)
  query ID                    query contract (+ SQL variant with --engine/--version; --param NAME=VALUE: SQL with
                              inline parameters and placeholder positions; --rows FILE: transformed raw rows)
  operation ID                SQL template for client operations (with --engine/--version and --param NAME=VALUE:
                              the rendered statements; a boolean is true or false)
  syntax ID                   EBNF (filtered with --version), examples; --sql checks a statement
  keywords [WORD]             keyword lists for --engine/--version (README, "Keyword lists")
  types [NAME]                data types of --engine/--version with their spellings (README, "Data types")
  objects [NAME]              system tables, views and procedures of --engine/--version (README, "System objects")
  functions [NAME]            built-in functions of --engine/--version with kinds and signatures (README, "Functions")
  tokens                      the tokens of --sql / --file (reference lexer; --setting NAME=VALUE for session settings)
  split                       the statements (or T-SQL batches) of --sql / --file a client sends
  highlight                   the token class of every token of --sql / --file (README, "Highlighting")
  complete                    completion at the | in --sql: slots, qualifier, relations, replace range, signature
  statement                   class and facts of each statement of --sql / --file (rows, writes, transaction,
                              changes); without --sql the rules (README, "Statement classification")
  diagnose                    syntax check of each statement of --sql / --file: status, range, expected tokens
                              (README, "Syntax diagnostics")
  errors                      location and class rules for server errors; --param code= (message=): name and class;
                              with --sql and --param code=/message= (position=,
                              line=; --setting for the session's settings): the range of the statement the server's
                              error points at (README, "Server errors")
  engine ID | lexical ID | protocol ID   the raw document (or --engine for engine/lexical)

IDs can be shortened to their last segment if unique (e.g. 'returning').

exit codes: 0 ok, 2 bad input, 3 query has no variant for this engine/version.

examples:
  dbspecs show profile --engine mariadb --version 11.4
  dbspecs show capability returning --engine mysql --version 8.0.13
  dbspecs show query list-indexes --engine postgresql --version 16
  dbspecs show syntax create-index --engine mysql --version 5.7 --sql "CREATE INDEX i ON t ((a+1))"
  dbspecs show tokens -e mysql -v 8.4 --setting sql_mode=ANSI_QUOTES --sql 'SELECT "a"'
  dbspecs show split -e postgresql -v 16 --file script.sql
  dbspecs show highlight -e mysql -v 8.4 --sql 'SELECT `a` FROM t -- c'
  dbspecs show errors -e postgresql -v 17 --sql 'SELECT 1 FORM t' --param code=42601 --param position=15
  dbspecs show errors -e mysql -v 8.4 --param code=1213
  dbspecs show statement -e mysql -v 8.4 --sql 'CREATE TABLE t (a INT); SELECT 1'
"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="dbspecs")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="validate all spec files").set_defaults(func=cmd_validate)
    p = sub.add_parser("build", help="bundle specs into dist/db-specs.json")
    p.add_argument("--out", default=str(ROOT / "dist" / "db-specs.json"))
    p.set_defaults(func=cmd_build)
    p = sub.add_parser("test", help="run probes and test cases against containers")
    p.add_argument("--target", action="append", help="target id or engine (repeatable)")
    p.add_argument("--extended", action="store_true", help="include tier: extended targets (older versions)")
    p.add_argument("--only", action="append", metavar="KIND[:ID]",
                   help="run only these checks (repeatable, fnmatch): syntax:dml.update, probe:dml.*, test:ddl-*, "
                        "query:introspection.list-columns / operation:ddl.* (the test cases using them), keywords, "
                        "types, functions, objects, inventory, protocol, connect, ident, split[:id], highlight[:id], completion[:id], diagnostics[:id], name-roles[:id], errors[:id], error-classes[:id], error-codes, statements[:id]; results are merged into the stored ones (README, Testing)")
    p.add_argument("-j", "--jobs", type=int, default=1, help="targets tested in parallel (default 1)")
    p.add_argument("--resume", action="store_true",
                   help="continue the last (interrupted) run with the same --only / --extended / --full: skip targets it finished")
    p.add_argument("--full", action="store_true",
                   help="run the whole suite on role: boundary targets too (default: only the specs with a version "
                        "between their neighbouring targets, plus the generated lists)")
    p.add_argument("--no-cache", action="store_true",
                   help="send every syntax example to the server instead of reusing stored answers (they are "
                        "stored again); answers expire after 7 days anyway (README, Syntax result cache)")
    p.set_defaults(func=cmd_test)
    sub.add_parser("coverage", help="write COVERAGE.md and dist/coverage.html (matrix spec x engine + roadmap)").set_defaults(func=cmd_coverage)
    p = sub.add_parser("keywords", help="generate keywords/<engine>/<version>.yaml from the test targets")
    p.add_argument("--target", action="append", help="target id or engine (repeatable)")
    p.add_argument("--extended", action="store_true", help="include tier: extended targets")
    p.set_defaults(func=cmd_keywords)
    p = sub.add_parser("types", help="generate type-lists/<engine>/<version>.yaml from the test targets")
    p.add_argument("--target", action="append", help="target id or engine (repeatable)")
    p.add_argument("--extended", action="store_true", help="include tier: extended targets")
    p.set_defaults(func=cmd_types)
    p = sub.add_parser("functions", help="generate function-lists/<engine>/<version>.yaml from the test targets")
    p.add_argument("--target", action="append", help="target id or engine (repeatable)")
    p.add_argument("--extended", action="store_true", help="include tier: extended targets")
    p.set_defaults(func=cmd_functions)
    p = sub.add_parser("objects", help="generate object-lists/<engine>/<version>.yaml (system tables, views, procedures) from the test targets")
    p.add_argument("--target", action="append", help="target id or engine (repeatable)")
    p.add_argument("--extended", action="store_true", help="include the tier: extended targets")
    p.add_argument("-j", "--jobs", type=int, default=4, help="targets at the same time (default 4)")
    p.set_defaults(func=cmd_objects)
    p = sub.add_parser("error-codes", help="generate error-lists/<engine>/<version>.yaml (sources at the inventoried versions; SQL Server: the targets)")
    p.add_argument("--target", action="append", help="target id or engine (repeatable)")
    p.add_argument("--extended", action="store_true", help="include tier: extended targets (SQL Server)")
    p.set_defaults(func=cmd_error_codes)
    p = sub.add_parser("name-roles", help="generate tests/name-roles/<engine>.yaml: what the newest server of each engine says about the name roles")
    p.add_argument("--target", action="append", metavar="ENGINE", help="engine (repeatable; default: all)")
    p.set_defaults(func=cmd_name_roles)
    p = sub.add_parser("inventory", help="generate inventory/<engine>/<version>.yaml from the engine's sources")
    p.add_argument("--target", action="append", required=True, help="target id or engine (repeatable)")
    p.add_argument("--extended", action="store_true", help="include tier: extended targets")
    p.set_defaults(func=cmd_inventory)
    p = sub.add_parser("inventory-diff", help="items added (+) / removed (-) between two inventory versions")
    p.add_argument("engine")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--all", action="store_true", help="also docs items (default: keywords, grammar, plugins)")
    p.set_defaults(func=cmd_inventory_diff)
    p = sub.add_parser("show", help="resolve specs for an engine/version (for people and agents)",
                       epilog=SHOW_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("kind", help="list, profile, connection, capability, query, operation, syntax, engine, lexical, protocol")
    p.add_argument("id", nargs="?", help="spec id (or kind for 'list')")
    p.add_argument("--engine", "-e")
    p.add_argument("--version", "-v", help="server version, e.g. 8.0.13 (range bounds: since incl., until excl.)")
    p.add_argument("--sql", help="syntax: check this statement against the grammar; tokens / split / highlight: the input")
    p.add_argument("--file", help="tokens / split / highlight: read the input from this file")
    p.add_argument("--setting", action="append", metavar="NAME=VALUE",
                   help="tokens / split / highlight: a session setting (sql_mode=ANSI_QUOTES,NO_BACKSLASH_ESCAPES); repeatable")
    p.add_argument("--param", action="append", metavar="NAME=VALUE",
                   help="split: whole_executable_comments=true (README, Splitting); query: a parameter; adds the SQL with inline parameters and the placeholder positions")
    p.add_argument("--rows", metavar="FILE",
                   help="query: raw rows (JSON list of objects, values text or null) to run the variant's transform on")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_show)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
