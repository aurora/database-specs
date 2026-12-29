"""What a server says and takes while a client connects (README, "Connecting"): the first answer read from a plain
socket, and connections with parameters, checked against `connection` of the engine's protocol profile.

The drivers hide most of this (the method offered, TLS, the SQLSTATE of a failed login), so the start of a connection
is spoken here directly; sessions that run a query use the drivers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import socket
import ssl
import struct

# capability flags of the mysql protocol announced by a server, by bit
MYSQL_CAPABILITIES = {
    0: "LONG_PASSWORD", 1: "FOUND_ROWS", 3: "CONNECT_WITH_DB", 4: "NO_SCHEMA", 5: "COMPRESS", 7: "LOCAL_FILES",
    8: "IGNORE_SPACE", 9: "PROTOCOL_41", 10: "INTERACTIVE", 11: "SSL", 15: "SECURE_CONNECTION", 16: "MULTI_STATEMENTS",
    17: "MULTI_RESULTS", 18: "PS_MULTI_RESULTS", 19: "PLUGIN_AUTH", 20: "CONNECT_ATTRS",
    21: "PLUGIN_AUTH_LENENC_CLIENT_DATA", 22: "CAN_HANDLE_EXPIRED_PASSWORDS", 23: "SESSION_TRACK", 24: "DEPRECATE_EOF",
    25: "OPTIONAL_RESULTSET_METADATA", 26: "ZSTD_COMPRESSION_ALGORITHM", 27: "QUERY_ATTRIBUTES",
    28: "MULTI_FACTOR_AUTHENTICATION",
}
PG_AUTH = {0: "trust", 3: "password", 5: "md5", 7: "gss", 9: "sspi"}
TIMEOUT = 10.0


class LoginError(Exception):
    """A connection the server refused: its error code (SQLSTATE for postgresql) and message."""

    def __init__(self, code, message: str):
        super().__init__(f"{code} {message}")
        self.code, self.message = code, message


def _read(sock, n: int) -> bytes:
    data = b""
    while len(data) < n:
        part = sock.recv(n - len(data))
        if not part:
            raise ConnectionError(f"connection closed after {len(data)} of {n} bytes")
        data += part
    return data


def _open(server):
    return socket.create_connection((server.host, server.port), TIMEOUT)


# --- the first answer -------------------------------------------------------------------------------------------------

def mysql_greeting(server) -> dict:
    with _open(server) as sock:
        size = int.from_bytes(_read(sock, 4)[:3], "little")
        body = _read(sock, size)
    if body[0] == 0xFF:
        raise LoginError(int.from_bytes(body[1:3], "little"), body[3:].decode("utf-8", "replace"))
    end = body.index(0, 1)
    pos = end + 1 + 4 + 8 + 1  # thread id, first part of the scramble, filler
    caps = int.from_bytes(body[pos:pos + 2], "little") | int.from_bytes(body[pos + 5:pos + 7], "little") << 16
    scramble = body[pos + 7]
    names = [name for bit, name in MYSQL_CAPABILITIES.items() if caps >> bit & 1]
    method = None
    if "PLUGIN_AUTH" in names:
        method = body[pos + 18 + max(13, scramble - 8):].split(b"\0")[0].decode()
    return {"server_version": body[1:end].decode("utf-8", "replace"), "capabilities": names,
            "tls": "SSL" in names, "method": method}


def _pg_startup(sock, params: dict):
    body = struct.pack("!i", 196608) + b"".join(k.encode() + b"\0" + v.encode() + b"\0" for k, v in params.items()) + b"\0"
    sock.sendall(struct.pack("!i", len(body) + 4) + body)


def _pg_message(sock) -> tuple[bytes, bytes]:
    kind = _read(sock, 1)
    return kind, _read(sock, struct.unpack("!i", _read(sock, 4))[0] - 4)


def _pg_error(body: bytes) -> LoginError:
    fields = {f[:1]: f[1:].decode("utf-8", "replace") for f in body.split(b"\0") if f}
    return LoginError(fields.get(b"C"), fields.get(b"M", ""))


def postgresql_greeting(server, user: str = "postgres") -> dict:
    """The answer to an SSLRequest and the method asked for (which depends on pg_hba.conf and on the stored secret)."""
    with _open(server) as sock:
        sock.sendall(struct.pack("!ii", 8, 80877103))
        tls = _read(sock, 1) == b"S"
    with _open(server) as sock:
        _pg_startup(sock, {"user": user})
        kind, body = _pg_message(sock)
    if kind == b"E":
        raise _pg_error(body)
    code = struct.unpack("!i", body[:4])[0]
    method = body[4:].split(b"\0")[0].decode().lower() if code == 10 else PG_AUTH.get(code, str(code))
    return {"tls": tls, "method": method}


def postgresql_login(server, user: str, password: str, params: dict) -> dict:
    """A login by the wire protocol, for the SQLSTATE of a refusal (libpq does not expose it); returns the parameters
    the server reports."""
    with _open(server) as sock:
        _pg_startup(sock, {"user": user, **params})
        nonce, first, signature, status = base64.b64encode(os.urandom(18)).decode(), "", b"", {}
        while True:
            kind, body = _pg_message(sock)
            if kind == b"E":
                raise _pg_error(body)
            if kind == b"S":
                name, value = body.split(b"\0")[:2]
                status[name.decode()] = value.decode()
            if kind == b"Z":
                sock.sendall(b"X" + struct.pack("!i", 4))
                return status
            if kind != b"R":
                continue
            code, data = struct.unpack("!i", body[:4])[0], body[4:]
            if code == 5:
                inner = hashlib.md5((password + user).encode()).hexdigest()
                answer = b"md5" + hashlib.md5(inner.encode() + data).hexdigest().encode() + b"\0"
            elif code == 10:
                first = f"n=,r={nonce}"
                text = ("n,," + first).encode()
                answer = b"SCRAM-SHA-256\0" + struct.pack("!i", len(text)) + text
            elif code == 11:
                part = dict(p.split("=", 1) for p in data.decode().split(","))
                salted = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(part["s"]), int(part["i"]))
                key = hmac.digest(salted, b"Client Key", "sha256")
                final = f"c=biws,r={part['r']}"
                signature = hmac.digest(hashlib.sha256(key).digest(), f"{first},{data.decode()},{final}".encode(), "sha256")
                proof = base64.b64encode(bytes(a ^ b for a, b in zip(key, signature))).decode()
                answer = f"{final},p={proof}".encode()
            else:
                continue
            sock.sendall(b"p" + struct.pack("!i", len(answer) + 4) + answer)


def postgresql_direct_tls(server) -> bool:
    """TLS without an SSLRequest (ALPN `postgresql`)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.set_alpn_protocols(["postgresql"])
    try:
        with _open(server) as sock, ctx.wrap_socket(sock) as tls:
            return tls.selected_alpn_protocol() == "postgresql"
    except (ssl.SSLError, ConnectionError):
        return False


def tds_greeting(server) -> dict:
    """PRELOGIN with ENCRYPT_ON: the answer 1 / 3 (on / required) means TLS, 2 means the server has none."""
    body = struct.pack(">BHHBHHB", 0, 11, 6, 1, 17, 1, 255) + bytes(6) + b"\x01"
    with _open(server) as sock:
        sock.sendall(struct.pack(">BBHHBB", 0x12, 1, 8 + len(body), 0, 0, 0) + body)
        answer = _read(sock, struct.unpack(">H", _read(sock, 8)[2:4])[0] - 8)
    pos = 0
    while answer[pos] != 255:
        token, start, _size = struct.unpack(">BHH", answer[pos:pos + 5])
        if token == 1:
            return {"tls": answer[start] in (1, 3), "method": None}
        pos += 5
    raise ConnectionError("PRELOGIN answer without ENCRYPTION")


def tds_login(server, user: str, password: str, params: dict) -> None:
    """A SQL login without encryption (PRELOGIN with ENCRYPT_NOT_SUP), for the first error number of a refusal: the
    drivers report the last one. `params`: hostname, appname, database, language."""
    def packet(kind: int, body: bytes) -> bytes:
        return struct.pack(">BBHHBB", kind, 1, 8 + len(body), 0, 1, 0) + body

    texts = [params.get("hostname", "dbspecs"), user, password, params.get("appname", "dbspecs"), "", "", "dbspecs",
             params.get("language", ""), params.get("database", "")]
    head, data = b"", b""
    for i, text in enumerate(texts):
        raw = text.encode("utf-16-le")
        if i == 2:  # the password: nibbles swapped, then XOR 0xA5
            raw = bytes(((b << 4 | b >> 4) & 0xFF) ^ 0xA5 for b in raw)
        head += struct.pack("<HH", 94 + len(data), len(text))
        data += raw
    end = 94 + len(data)
    head += bytes(6) + struct.pack("<HHHHHHI", end, 0, end, 0, end, 0, 0)  # client id; SSPI, file, new password: none
    fixed = struct.pack("<IIIIIBBBBiI", 0x74000004, 4096, 7, os.getpid() & 0x7FFFFFFF, 0, 0xE0, 0x03, 0, 0, 0, 0x409)
    login = struct.pack("<I", 4 + len(fixed) + len(head) + len(data)) + fixed + head + data
    prelogin = struct.pack(">BHHBHHB", 0, 11, 6, 1, 17, 1, 255) + bytes(6) + b"\x02"
    with _open(server) as sock:
        sock.sendall(packet(0x12, prelogin))
        _read(sock, struct.unpack(">H", _read(sock, 8)[2:4])[0] - 8)
        sock.sendall(packet(0x10, login))
        answer, last = b"", 0
        while not last & 1:
            header = _read(sock, 8)
            last = header[1]
            answer += _read(sock, struct.unpack(">H", header[2:4])[0] - 8)
    pos = 0
    while pos < len(answer) and answer[pos] in (0xAA, 0xAB, 0xAD, 0xE3):  # ERROR, INFO, LOGINACK, ENVCHANGE
        size = struct.unpack("<H", answer[pos + 1:pos + 3])[0]
        if answer[pos] == 0xAA:
            number = struct.unpack("<i", answer[pos + 3:pos + 7])[0]
            length = struct.unpack("<H", answer[pos + 9:pos + 11])[0]
            raise LoginError(number, answer[pos + 11:pos + 11 + 2 * length].decode("utf-16-le"))
        if answer[pos] == 0xAD:
            return
        pos += 3 + size
    raise ConnectionError(f"no LOGINACK in the answer to LOGIN7: {answer[:20].hex()}")


GREETINGS = {"mysql": mysql_greeting, "postgresql": postgresql_greeting, "tds": tds_greeting}


# --- the checks of `dbspecs test` (kind connect) -----------------------------------------------------------------------

MYSQL_FLAGS = {"found-rows": 1 << 1, "local-files": 1 << 7, "ignore-space": 1 << 8, "interactive": 1 << 10,
               "multi-statements": 1 << 16}
PG_KEYS = {"database": "database", "application-name": "application_name", "charset": "client_encoding",
           "options": "options", "replication": "replication"}
TDS_KEYS = {"database": "database", "application-name": "appname", "host-name": "hostname", "language": "language"}


def _accounts(server) -> tuple[str, str]:
    from .servers import MSSQL_PASSWORD, PASSWORD

    return {"mysql": ("root", PASSWORD), "mariadb": ("root", PASSWORD), "postgresql": ("postgres", PASSWORD),
            "sqlserver": ("sa", MSSQL_PASSWORD)}.get(server.engine, ("root", ""))


def session(server, protocol: str, params: dict, tls: bool | None = None, user: str | None = None,
            password: str | None = None):
    """A driver connection with neutral parameters; tls None: whatever the driver does by itself."""
    from .servers import DATABASE

    name, secret = _accounts(server)
    name = params.get("user", user or name)
    secret = params.get("password", secret if password is None else password)
    if protocol == "mysql":
        import pymysql

        kw = {}
        if tls is not None:
            kw = {"ssl": {"check_hostname": False, "verify_mode": "none"}} if tls else {"ssl_disabled": True}
        flags = 0
        for pid, value in params.items():
            if pid in MYSQL_FLAGS:
                flags |= MYSQL_FLAGS[pid]
            elif pid in ("database", "charset"):
                kw[pid] = value
            elif pid == "application-name":
                kw["program_name"] = value
        return pymysql.connect(host=server.host, port=server.port, user=name, password=secret, client_flag=flags,
                               autocommit=True, connect_timeout=TIMEOUT, **kw)
    if protocol == "postgresql":
        import psycopg

        kw = {{"database": "dbname"}.get(PG_KEYS[p], PG_KEYS[p]): v for p, v in params.items() if p in PG_KEYS}
        if tls is not None:
            kw["sslmode"] = "require" if tls else "disable"
        return psycopg.connect(**{"host": server.host, "port": server.port, "user": name, "password": secret,
                                  "dbname": DATABASE, "autocommit": True, "connect_timeout": int(TIMEOUT), **kw})
    import pymssql

    kw = {TDS_KEYS[p]: v for p, v in params.items() if p in ("database", "application-name")}
    if tls is not None:
        kw["encryption"] = "require" if tls else "off"
    return pymssql.connect(server=server.host, port=str(server.port), user=name, password=secret, autocommit=True,
                           login_timeout=int(TIMEOUT), **kw)


def refusal(server, protocol: str, param: str, value: str):
    """The error code of a connection with one parameter set to a bad value; None when the server takes it."""
    name, secret = _accounts(server)
    if param == "user":
        name = value
    if param == "password":
        secret = value
    try:
        if protocol == "postgresql":
            if param == "settings":
                params = dict([value.split("=", 1)])
            else:
                params = {PG_KEYS[param]: value} if param in PG_KEYS else {}
            postgresql_login(server, name, secret, params)
        elif protocol == "tds":
            tds_login(server, name, secret, {TDS_KEYS[param]: value} if param in TDS_KEYS else {})
        else:
            session(server, protocol, {param: value}).close()
    except LoginError as exc:
        return exc.code
    except Exception as exc:
        return server.error_info(exc)[0]
    return None


def _first(conn, sql: str, column: str | None = None) -> str | None:
    with conn.cursor() as cur:
        cur.execute(sql)
        row = cur.fetchone()
        if row is None:
            return None
        pos = 0 if column is None else [d[0].lower() for d in cur.description].index(column.lower())
        value = row[pos]
    return value.decode() if isinstance(value, bytes) else str(value)


# a login with a method of its own: the statements that make the account; the drivers here have no other methods
USER = "dbspecs_auth"
MYSQL_METHODS = ("mysql_native_password", "mysql_old_password", "sha256_password", "caching_sha2_password")


def check_method(server, protocol: str, method: str) -> str | None:
    """Create an account with the method, log in, drop it: a problem, None when it works, "skip" when the method cannot
    be tried here."""
    from .servers import DATABASE
    from .specs import in_range

    secret = "dbspecs-Auth1"
    if protocol == "mysql" and server.engine in ("mysql", "mariadb") and method in MYSQL_METHODS:
        create = [f"CREATE USER {USER}@'%' IDENTIFIED WITH {method} BY '{secret}'"]
        if method == "mysql_native_password" and not in_range(server.version, {"since": {"mysql": "5.7"}.get(server.engine, "10.4")}):
            create = [f"CREATE USER {USER}@'%' IDENTIFIED BY '{secret}'"]  # no statement with method and password yet
        elif server.engine == "mariadb":
            create = [f"CREATE USER {USER}@'%' IDENTIFIED VIA {method} USING PASSWORD('{secret}')"]
        drop = f"DROP USER {USER}@'%'"
    elif protocol == "postgresql" and method in ("md5", "scram-sha-256"):
        create = [f"SET password_encryption = '{method}'", f"CREATE ROLE {USER} LOGIN PASSWORD '{secret}'"]
        drop = f"DROP ROLE {USER}"
    else:
        return "skip"
    admin = server.connect()
    try:
        with admin.cursor() as cur:
            for sql in create:
                try:
                    cur.execute(sql)
                except Exception as exc:
                    return f"{sql.replace(secret, '...')}: {exc}"
            try:
                if protocol == "postgresql":
                    offered = postgresql_greeting(server, USER)["method"]
                    if offered != method:
                        return f"the server asks for {offered}"
                    postgresql_login(server, USER, secret, {"database": DATABASE})
                else:
                    session(server, protocol, {}, user=USER, password=secret).close()
            except Exception as exc:
                return f"login failed: {exc}"
            finally:
                cur.execute(drop)
    finally:
        admin.close()
    return None


def run_connect(specs, server, report):
    """Results `<protocol>.greeting`, `.tls`, `.authentication.<method>`, `.parameter.<id>` for every protocol profile
    with `connection`."""
    from .runner import Result
    from .specs import in_range, statement_for

    def add(name: str, problems: list[str], detail: str = ""):
        report.add(Result(server.target["id"], server.version, "connect", name, "fail" if problems else "pass",
                          "; ".join(problems) or detail))

    for prof in specs.get("engine", server.engine)["protocols"]:
        spec = prof.get("connection")
        if not spec:
            continue
        pid = prof["id"]
        try:
            greeting = GREETINGS[pid](server)
        except Exception as exc:
            add(f"{pid}.greeting", [f"no first answer: {type(exc).__name__}: {exc}"])
            continue
        # the first answer
        problems = []
        default = statement_for(spec.get("default_authentication", []), server.version)
        if greeting["method"] != (default["id"] if default else None):
            problems.append(f"offers {greeting['method']}, expected {default['id'] if default else 'no method'}")
        offered = statement_for(spec["tls_offered"], server.version)
        expected = {"by-default": True, "never": False}.get(offered["offered"] if offered else "", bool(server.target.get("tls")))
        if greeting["tls"] != expected:
            problems.append(f"TLS offered: {greeting['tls']}, expected {expected}")
        if "capabilities" in greeting:
            missing = sorted(set(prof.get("handshake", {}).get("capabilities", [])) - set(greeting["capabilities"]))
            if missing:
                problems.append(f"does not announce {', '.join(missing)}")
        add(f"{pid}.greeting", problems, f"method {greeting['method']}, TLS {'yes' if greeting['tls'] else 'no'}")
        # sessions with and without TLS
        if greeting["tls"] and "tls_query" in spec:
            q, problems = spec["tls_query"], []
            for tls in (False, True):
                try:
                    with session(server, pid, {}, tls=tls) as conn:
                        value = _first(conn, q["sql"], q["column"])
                    if bool(re.search(q["encrypted"], value or "")) != tls:
                        problems.append(f"TLS {'on' if tls else 'off'}: tls_query gives {value!r}")
                except Exception as exc:
                    problems.append(f"TLS {'on' if tls else 'off'}: {type(exc).__name__}: {exc}")
            if pid == "postgresql":
                direct = postgresql_direct_tls(server)
                if direct != in_range(server.version, {"since": "17"}):
                    problems.append(f"TLS without a request: {direct}")
            add(f"{pid}.tls", problems)
        # methods
        for method in specs.get("protocol", pid).get("authentication", []):
            st = statement_for(method["engines"].get(server.engine, []), server.version)
            if not st or st["status"] == "unknown":
                continue
            problem = check_method(server, pid, method["id"])
            if problem == "skip":
                continue
            works = problem is None
            if works != (st["status"] == "supported"):
                add(f"{pid}.authentication.{method['id']}", [problem or f"works, expected {st['status']}"])
            else:
                add(f"{pid}.authentication.{method['id']}", [])
        # parameters
        for param in spec["parameters"]:
            if not in_range(server.version, param) or not ("example" in param or param.get("rejects")):
                continue
            problems = []
            if "example" in param:
                want = param.get("verify", {}).get("returns", param["example"])
                try:
                    with session(server, pid, {param["id"]: param["example"]}) as conn:
                        got = _first(conn, param["verify"]["sql"]) if "verify" in param else want
                    if got != want:
                        problems.append(f"{param['example']}: {param['verify']['sql']} gives {got!r}, expected {want!r}")
                except Exception as exc:
                    problems.append(f"{param['example']}: {type(exc).__name__}: {exc}")
            for rej in param.get("rejects", []):
                if in_range(server.version, rej):
                    code = refusal(server, pid, param["id"], rej["value"])
                    if code != rej["code"]:
                        problems.append(f"{rej['value']}: error {code}, expected {rej['code']}")
            add(f"{pid}.parameter.{param['id']}", problems)
