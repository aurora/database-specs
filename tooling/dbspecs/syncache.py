"""Cache of server answers to syntax examples (README, "Testing", "Syntax result cache").

Whether a server accepts an example depends only on the server (image, start options) and on the statements sent
(spec and example setup, the example as sent, cleanup) - not on the grammar or the `expect`. The cache stores that
answer per target, keyed by a hash of those statements; a run reuses an answer and checks only the grammar and the
expectation again. Answers expire after MAX_AGE, so every example meets its server again at least weekly.

The server key also holds the driver versions and, for SQLite, the worker's source, so upgrading a driver or
editing sqlite_worker.py discards the answers by itself. Bump CACHE_VERSION whenever the way statements reach the
server changes otherwise (connection settings, how setup / cleanup or the example are executed, server_sql): all
stored answers are then discarded.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import subprocess
import threading

from .specs import ROOT

CACHE_VERSION = 1
MAX_AGE = dt.timedelta(days=7)
CACHE_DIR = ROOT / "dist" / "cache" / "syntax-results"
DRIVERS = ("pymysql", "psycopg", "pymssql")


class VersionMismatch(RuntimeError):
    """The started server reports another version than the cache file: the file is dropped, the target fails."""


def _driver_versions() -> str:
    from importlib.metadata import PackageNotFoundError, version

    out = []
    for name in DRIVERS:
        try:
            out.append(f"{name}={version(name)}")
        except PackageNotFoundError:
            out.append(f"{name}=-")
    return ",".join(out)


def server_key(target: dict) -> str | None:
    """Identity of the server a target starts: image id, the build context of a locally built image, or the local
    SQLite, plus the engine's start options. None when it cannot be told without starting it (image not present yet)."""
    from .servers import ENGINE_SETUP, container_cli

    setup = ENGINE_SETUP[target["engine"]]
    if setup.get("embedded") and not target.get("image"):
        import sqlite3
        import sys

        conn = sqlite3.connect(":memory:")
        try:
            options = ",".join(r[0] for r in conn.execute("PRAGMA compile_options"))
        finally:
            conn.close()
        ident = f"local:{sys.executable}:{sys.version.split()[0]}:{sqlite3.sqlite_version}:{options}"
    elif target.get("build"):
        # a local build's image id changes with every rebuild; its Dockerfile pins the vendor files by checksum, so
        # the build context identifies the server (the base image is assumed not to change what the server parses)
        h = hashlib.sha256()
        for path in sorted((ROOT / target["build"]).rglob("*")):
            if path.is_file():
                h.update(f"{path.relative_to(ROOT)}\0".encode() + path.read_bytes() + b"\0")
        ident = f"build:{h.hexdigest()}"
    else:
        image = target["image"]
        try:
            out = subprocess.run([container_cli(), "image", "inspect", "--format", "{{.Id}}", image],
                                 capture_output=True, text=True, timeout=60)
        except Exception:
            return None
        if out.returncode != 0 or not out.stdout.strip():
            return None
        ident = out.stdout.strip().splitlines()[0]
    options = json.dumps([{k: v for k, v in setup.items() if not callable(v)},
                          {k: v for k, v in target.items() if k not in ("role", "tier", "notes")}],
                         sort_keys=True, default=str)
    if setup.get("embedded"):
        from .servers import WORKER_SOURCE

        ident += ":" + hashlib.sha256(WORKER_SOURCE.read_bytes()).hexdigest()
    return hashlib.sha256(f"{CACHE_VERSION}\0{ident}\0{options}\0{_driver_versions()}".encode()).hexdigest()


def example_key(statements: list) -> str:
    return hashlib.sha256(json.dumps(statements, ensure_ascii=False).encode()).hexdigest()


class SyntaxCache:
    """The stored answers of one target. `enabled` False (`--no-cache`): nothing is read, every answer is
    observed again and stored."""

    def __init__(self, target: dict, enabled: bool = True):
        self.path = CACHE_DIR / f"{target['id']}.json"
        self.enabled = enabled
        self.key = server_key(target)
        self.version = ""
        self.entries: dict[str, dict] = {}
        self.hits = self.misses = self.stale = 0
        self.discarded = False
        self._lock = threading.Lock()
        if self.key is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("server") != self.key or not isinstance(data.get("entries"), dict):
            return  # another server, or not a file this code wrote: no cache
        self.version = data.get("version", "") if isinstance(data.get("version"), str) else ""
        for key, entry in data["entries"].items():
            try:
                if isinstance(entry["ok"], bool) and dt.datetime.fromisoformat(entry["at"]).tzinfo is not None:
                    self.entries[key] = entry
            except (KeyError, TypeError, ValueError):
                continue

    def get(self, key: str) -> tuple[bool, str, dict] | None:
        """(accepted, first line of the error, {code, message}) - the code and message the server sent, which
        tell a syntax error from a semantic one (README, "Syntax result cache"). A rejection stored without them
        (an older file) counts as missing, so it is observed once more."""
        if not self.enabled or self.key is None:
            self.misses += 1
            return None
        entry = self.entries.get(key)
        if entry is None:
            self.misses += 1
            return None
        if dt.datetime.fromisoformat(entry["at"]) < dt.datetime.now(dt.timezone.utc) - MAX_AGE:
            self.stale += 1
            return None
        if not entry["ok"] and "server_error" not in entry:
            self.stale += 1
            return None
        self.hits += 1
        return entry["ok"], entry.get("error", ""), entry.get("server_error", {})

    def put(self, key: str, ok: bool, error: str, server_error: dict | None = None):
        with self._lock:
            entry = {"ok": ok, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            if error:
                entry["error"] = error
            if not ok:
                entry["server_error"] = server_error or {}
            self.entries[key] = entry

    def discard(self):
        """Forget every answer and remove the file (the server is not the one the file was written for)."""
        self.entries, self.version, self.discarded = {}, "", True
        try:
            self.path.unlink()
        except OSError:
            pass

    def save(self, version: str, key: str | None = None):
        """Store the answers (expired ones dropped). `key`: the server key once the image exists (first run)."""
        self.key = self.key or key
        if self.key is None or not version:
            return
        from .cli import write_atomic

        limit = dt.datetime.now(dt.timezone.utc) - MAX_AGE
        entries = {k: e for k, e in self.entries.items() if dt.datetime.fromisoformat(e["at"]) >= limit}
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        write_atomic(self.path, json.dumps({"server": self.key, "version": version, "entries": entries},
                                           sort_keys=True) + "\n")

    def summary(self) -> str:
        return f"syntax cache: {self.hits} reused, {self.misses + self.stale} run ({self.stale} expired)"
