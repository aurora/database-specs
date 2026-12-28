"""Throw-away database containers and DB-API connections."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import pymssql
import pymysql

PASSWORD = "dbspecs-test"
MSSQL_PASSWORD = "Dbspecs-test1"  # SQL Server enforces password complexity
DATABASE = "dbspecs"

ENGINE_SETUP = {
    "mysql": {
        "port": 3306,
        "env": {"MYSQL_ROOT_PASSWORD": PASSWORD, "MYSQL_DATABASE": DATABASE},
        # The official 8.0.12 - 8.0.28 images start with secure_file_priv = NULL (no server-side files); the others
        # use /var/lib/mysql-files/, which those images lack. /tmp exists everywhere, so dml.load-data examples behave the same on all targets.
        "args": ["--secure-file-priv=/tmp"],
        "schema": DATABASE,
    },
    "mariadb": {
        "port": 3306,
        # Images built before the MARIADB_* names (10.3.0 - 10.3.2x and older) only read MYSQL_*.
        "env": {"MARIADB_ROOT_PASSWORD": PASSWORD, "MARIADB_DATABASE": DATABASE,
                "MYSQL_ROOT_PASSWORD": PASSWORD, "MYSQL_DATABASE": DATABASE},
        "schema": DATABASE,
    },
    "postgresql": {
        "port": 5432,
        "env": {"POSTGRES_PASSWORD": PASSWORD, "POSTGRES_DB": DATABASE},
        "schema": "public",
    },
    "sqlserver": {
        "port": 1433,
        # ACCEPT_EULA: accepting the SQL Server Developer Edition license for local tests was
        # approved by the repository owner (Developer Edition is licensed for dev/test only).
        "env": {"ACCEPT_EULA": "Y", "MSSQL_SA_PASSWORD": MSSQL_PASSWORD, "MSSQL_PID": "Developer"},
        "schema": "dbo",
    },
    "manticore": {
        "port": 9306,
        "env": {},
        "schema": "Manticore",  # no databases: DATABASE() always returns 'Manticore'
        # Buddy (a sidecar of searchd) handles ALTER TABLE ... RENAME, SHOW QUERIES and more; it starts after the
        # daemon answers. Until then those statements are syntax errors. SHOW VERSION lists a Buddy row once it is
        # up (observed on every Manticore test target: neither for the first ~0.5 s, then both).
        "ready_query": "SHOW VERSION",
        "ready": lambda rows: any(str(r[0]).lower() == "buddy" for r in rows),
    },
    "sphinx": {
        "port": 9306,
        "env": {},
        "schema": "default",  # no databases at all; query contracts echo this as schema_name
    },
    # embedded: no container port; a worker process (tooling/dbspecs/sqlite_worker.py) runs
    # locally or inside a python:*-slim image and uses the SQLite linked into that Python
    "sqlite": {"embedded": True, "schema": "main"},
}

# Data directories kept in memory (tmpfs). Every DDL statement of these servers waits for the disk (fsync), so with
# several containers the tests waited for it and servers missed the start timeout. Not part of ENGINE_SETUP: where the
# files are does not change an answer, so it must not change the key of the syntax cache. The size is a limit, only
# used pages take memory (about 250 MB per server).
MEMORY_DIRS = {"mysql": "/var/lib/mysql:rw,size=2g", "mariadb": "/var/lib/mysql:rw,size=2g"}

WORKER_SOURCE = Path(__file__).with_name("sqlite_worker.py")


class EmbeddedError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code  # the SQLite result code (workers on Python 3.11+), else None


class WorkerProcess:
    """JSON-lines client for sqlite_worker.py."""

    def __init__(self, args: list[str]):
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, bufsize=1)

    def request(self, req: dict) -> dict:
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("sqlite worker died: " + self.proc.stderr.read()[-2000:])
        return json.loads(line)

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=20)
        except Exception:
            self.proc.kill()


def _decode(v):
    return bytes.fromhex(v["$blob"]) if isinstance(v, dict) and "$blob" in v else v


class WorkerCursor:
    def __init__(self, worker: WorkerProcess, conn_id: int):
        self.worker = worker
        self.conn_id = conn_id
        self.description = None
        self._rows: list = []

    def execute(self, sql, params=None):
        resp = self.worker.request({"op": "execute", "conn": self.conn_id, "sql": sql, "params": params})
        if not resp["ok"]:
            raise EmbeddedError(resp["error"], resp.get("code"))
        cols = resp["columns"]
        self.description = [(c, None, None, None, None, None, None) for c in cols] if cols else None
        self._rows = [tuple(_decode(v) for v in r) for r in resp["rows"]]

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class WorkerConnection:
    """Minimal DB-API style wrapper: one SQLite connection in the worker (same database file)."""

    def __init__(self, worker: WorkerProcess):
        self.worker = worker
        self.conn_id = worker.request({"op": "connect"})["conn"]

    def cursor(self):
        return WorkerCursor(self.worker, self.conn_id)

    def close(self):
        if self.conn_id is not None:
            self.worker.request({"op": "close", "conn": self.conn_id})
            self.conn_id = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def container_cli() -> str:
    for cli in ("docker", "podman"):
        if shutil.which(cli):
            return cli
    raise RuntimeError("neither docker nor podman found")


@dataclass
class Server:
    target: dict
    host: str
    port: int
    version: str = ""
    worker: WorkerProcess | None = field(default=None, repr=False)

    @property
    def engine(self) -> str:
        return self.target["engine"]

    @property
    def schema(self) -> str:
        return ENGINE_SETUP[self.engine]["schema"]

    def run_script(self, conn, text: str, lexer=None):
        """Execute SQL that may contain several statements (e.g. reconstructed DDL). With a lexer whose dialect
        has a batch separator (T-SQL GO), the batches are sent one by one."""
        if self.engine == "sqlite":
            resp = conn.worker.request({"op": "script", "conn": conn.conn_id, "sql": text})
            if not resp["ok"]:
                raise EmbeddedError(resp["error"])
            return
        batches = [text]
        if lexer is not None and lexer.lexical["statements"].get("batch_separator"):
            from .lexer import split

            batches = [text[u.start:u.end] for u in split(lexer, text)]
        with conn.cursor() as cur:
            for batch in batches:
                if batch.strip():
                    cur.execute(batch)

    def error_info(self, exc: Exception) -> tuple:
        """(code, message, fields) of an error as the server sent it (README, "Server errors"): the message without
        what the driver adds; fields: PostgreSQL `position` (the P field), SQL Server `line` (of the batch, only for a
        message that names no procedure), SQL Server `severity` (of the ERROR token)."""
        if self.engine == "sqlite":
            text = str(exc.args[0]) if exc.args else str(exc)
            code = getattr(exc, "code", None)
            return code, text.split(": ", 1)[1] if ": " in text else text, {}
        if self.engine == "postgresql":
            diag = exc.diag
            fields = {}
            if diag.statement_position:
                fields["position"] = int(diag.statement_position)
            return diag.sqlstate, diag.message_primary, fields
        if self.engine == "sqlserver":
            inner = exc
            while inner is not None and not hasattr(inner, "line"):
                inner = inner.__cause__ or inner.__context__
            if inner is None:
                code, raw = exc.args[0], exc.args[1]
                return code, (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)).split("DB-Lib error message")[0], {}
            text = inner.text.decode("utf-8", "replace") if isinstance(inner.text, bytes) else str(inner.text)
            fields = ({} if inner.procname else {"line": inner.line}) | {"severity": inner.severity}
            return inner.number, text.split("DB-Lib error message")[0], fields
        code, raw = exc.args[0], exc.args[1] if len(exc.args) > 1 else ""
        return code, raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw), {}

    def format_sql(self, sql: str, lexer) -> str:
        """Placeholders: the spec's :name style -> what the test driver expects."""
        return sql if self.engine == "sqlite" else to_pyformat(sql, lexer)

    def connect(self, database: str = DATABASE, user: str | None = None, password: str | None = None):
        """A new session; `user` / `password` instead of the administrator (error-class tests)."""
        if self.engine == "sqlite":
            return WorkerConnection(self.worker)
        if self.engine in ("mysql", "mariadb"):  # mysql wire protocol
            return pymysql.connect(host=self.host, port=self.port, user=user or "root",
                                   password=PASSWORD if password is None else password,
                                   database=DATABASE, autocommit=True, connect_timeout=3)
        if self.engine in ("manticore", "sphinx"):  # mysql wire protocol, no authentication, no databases
            return pymysql.connect(host=self.host, port=self.port, user="root", autocommit=True,
                                   connect_timeout=3)
        if self.engine == "sqlserver":
            return pymssql.connect(server=self.host, port=self.port, user=user or "sa",
                                   password=MSSQL_PASSWORD if password is None else password,
                                   database=database, autocommit=True, login_timeout=3)
        if self.engine == "postgresql":
            return psycopg.connect(host=self.host, port=self.port, user=user or "postgres",
                                   password=PASSWORD if password is None else password,
                                   dbname=DATABASE, autocommit=True, connect_timeout=3)
        raise ValueError(self.engine)

    def check_ready(self):
        """Engines whose server answers before all of it is up (ENGINE_SETUP ready_query / ready)."""
        setup = ENGINE_SETUP[self.engine]
        if "ready_query" not in setup:
            return
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(setup["ready_query"])
            if not setup["ready"](cur.fetchall()):
                raise RuntimeError(f"not ready: {setup['ready_query']}")

    def detect_version(self) -> str:
        if self.engine == "sqlite":
            resp = self.worker.request({"op": "version"})
            self.version = resp["rows"][0][0]
            return self.version
        if self.engine == "sqlserver":
            # no database exists yet: connect to master and create it
            with self.connect("master") as conn, conn.cursor() as cur:
                cur.execute("SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128))")
                self.version = re.match(r"\d+\.\d+\.\d+", cur.fetchone()[0]).group(0)
                cur.execute(f"IF DB_ID('{DATABASE}') IS NULL CREATE DATABASE [{DATABASE}]")
            return self.version
        if self.engine == "sphinx":  # 2.x has no VERSION(): the handshake carries the version
            with self.connect() as conn:
                self.version = re.match(r"\d+\.\d+\.\d+", conn.server_version).group(0)
            return self.version
        with self.connect() as conn, conn.cursor() as cur:
            if self.engine in ("mysql", "mariadb", "manticore"):
                cur.execute("SELECT VERSION()")
                self.version = re.match(r"\d+\.\d+\.\d+", cur.fetchone()[0]).group(0)
            else:
                cur.execute("SHOW server_version_num")
                num = int(cur.fetchone()[0])
                self.version = f"{num // 10000}.{num % 10000}"
        return self.version


def build_image(target: dict) -> str:
    """Targets with `build: <dir>` (no official image): build the Dockerfile there; cached by the CLI."""
    from .specs import ROOT
    tag = f"dbspecs-{target['id']}:local"
    subprocess.run([container_cli(), "build", "-q", "-t", tag, str(ROOT / target["build"])],
                   check=True, capture_output=True, text=True)
    return tag


ATTEMPT_TIMEOUT = 15.0  # one readiness check; a server that accepts but does not answer must not block the loop


def _within(fn, seconds: float):
    """fn() in a daemon thread; TimeoutError when it has not returned after `seconds`. The drivers' own timeouts cover
    only the connection setup, not a server that accepts the connection and then stays silent. An abandoned attempt ends
    when the container is removed (its socket closes)."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as exc:  # handed to the caller
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError(f"no answer within {seconds:.0f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _ready(server: "Server") -> str:
    version = server.detect_version()
    server.check_ready()
    return version


def wait_ready(server: "Server", timeout: float, attempt_timeout: float = ATTEMPT_TIMEOUT) -> str:
    """Retry detect_version() and check_ready() until both answer; give up after `timeout` seconds in total, even when
    attempts hang."""
    deadline = time.monotonic() + timeout
    last = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"{server.target['id']}: server did not become ready within {timeout:.0f}s"
                               + (f" (last error: {last})" if last else ""))
        try:
            return _within(lambda: _ready(server), max(1.0, min(attempt_timeout, remaining)))
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}".splitlines()[0][:200]
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _labels(run_id: str | None) -> list[str]:
    """Every container is labelled `dbspecs`; a `test` run adds its id, so it can remove what an interrupted run left."""
    return ["--label", "dbspecs"] + (["--label", f"dbspecs.run={run_id}"] if run_id else [])


def remove_run_containers(run_id: str) -> int:
    """Remove the containers (and their anonymous volumes) of one `test` run; returns how many there were."""
    try:
        cli = container_cli()
    except RuntimeError:  # no container CLI: only local targets ran
        return 0
    ids = subprocess.run([cli, "ps", "-aq", "--filter", f"label=dbspecs.run={run_id}"],
                         capture_output=True, text=True).stdout.split()
    if ids:
        subprocess.run([cli, "rm", "-f", "-v", *ids], capture_output=True)
    return len(ids)


@contextmanager
def running(target: dict, timeout: float = 180, run_id: str | None = None):
    setup = ENGINE_SETUP[target["engine"]]
    if setup.get("embedded"):
        with _running_embedded(target, run_id) as server:
            yield server
        return
    cli = container_cli()
    image = target.get("image") or build_image(target)
    args = [cli, "run", "-d", "--rm", *_labels(run_id), "-p", f"127.0.0.1::{setup['port']}"]
    for k, v in setup["env"].items():
        args += ["-e", f"{k}={v}"]
    if target["engine"] in MEMORY_DIRS:
        args += ["--tmpfs", MEMORY_DIRS[target["engine"]]]
    args.append(image)
    args += setup.get("args", [])  # server options after the image (passed to the server by the image's entrypoint)
    cid = subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()
    try:
        out = subprocess.run([cli, "port", cid, f"{setup['port']}/tcp"], check=True,
                             capture_output=True, text=True).stdout.splitlines()[0]
        host, port = out.rsplit(":", 1)
        server = Server(target, host.strip("[]"), int(port))
        wait_ready(server, timeout)
        yield server
    finally:
        # -v: also the anonymous volumes of the image's VOLUME (not the directories of MEMORY_DIRS); an explicit rm
        # pre-empts --rm, which would remove them, so without -v every run leaves one volume per target behind
        subprocess.run([cli, "rm", "-f", "-v", cid], capture_output=True)


@contextmanager
def _running_embedded(target: dict, run_id: str | None = None):
    source = WORKER_SOURCE.read_text(encoding="utf-8")
    tmpdir = None
    if target.get("image"):
        args = [container_cli(), "run", "-i", "--rm", *_labels(run_id), target["image"], "python", "-c", source]
    else:  # the SQLite linked into this Python
        tmpdir = tempfile.mkdtemp(prefix="dbspecs-sqlite-")
        args = [sys.executable, "-c", source, str(Path(tmpdir) / "test.db")]
    worker = WorkerProcess(args)
    try:
        server = Server(target, "", 0, worker=worker)
        server.detect_version()
        yield server
    finally:
        worker.close()
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


def to_pyformat(sql: str, lexer) -> str:
    """Translate :name placeholders (README, "Queries and templates") to %(name)s; both drivers accept pyformat."""
    from .specs import placeholders

    out, pos = [], 0
    for start, end, name in placeholders(lexer, sql):
        out += [sql[pos:start].replace("%", "%%"), f"%({name})s"]
        pos = end
    return "".join(out) + sql[pos:].replace("%", "%%")


def fetch_dicts(cur) -> list[dict]:
    cols = [d[0] for d in cur.description]
    rows = []
    for row in cur.fetchall():
        rows.append({c: (v.decode() if isinstance(v, (bytes, bytearray)) else v) for c, v in zip(cols, row)})
    return rows
