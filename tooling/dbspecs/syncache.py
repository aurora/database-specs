"""Cache of server answers to syntax examples (README, "Testing", "Syntax result cache").

Whether a server accepts an example depends only on the server (image, start options) and on the statements sent
(spec and example setup, the example as sent, cleanup) - not on the grammar or the `expect`. The cache stores that
answer per target, keyed by a hash of those statements; a run reuses an answer and checks only the grammar and the
expectation again. Answers expire after MAX_AGE, so every example meets its server again at least weekly.

Bump CACHE_VERSION whenever the way statements reach the server changes (connection settings, how setup / cleanup
or the example are executed, server_sql): all stored answers are then discarded.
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


def server_key(target: dict) -> str | None:
    """Identity of the server a target starts: image id, the build context of a locally built image, or the local
    SQLite, plus the engine's start options. None when it cannot be told without starting it (image not present yet)."""
    from .servers import ENGINE_SETUP, container_cli

    setup = ENGINE_SETUP[target["engine"]]
    if setup.get("embedded") and not target.get("image"):
        import sqlite3
        import sys

        ident = f"local:{sys.version.split()[0]}:{sqlite3.sqlite_version}"
    elif target.get("build"):
        # a local build's image id changes with every rebuild; its Dockerfile pins the vendor files by checksum, so
        # the build context identifies the server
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
    return hashlib.sha256(f"{CACHE_VERSION}\0{ident}\0{options}".encode()).hexdigest()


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
        self._lock = threading.Lock()
        if self.key is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data.get("server") == self.key:
            self.version = data.get("version", "")
            self.entries = data.get("entries", {})

    def get(self, key: str) -> tuple[bool, str] | None:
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
        self.hits += 1
        return entry["ok"], entry.get("error", "")

    def put(self, key: str, ok: bool, error: str):
        with self._lock:
            entry = {"ok": ok, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            if error:
                entry["error"] = error
            self.entries[key] = entry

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
