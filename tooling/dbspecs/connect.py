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


def mysql_asked(server, user: str) -> str:
    """The method the server asks an account for: the answer names a method no server has, so the server has to switch."""
    with _open(server) as sock:
        _read(sock, int.from_bytes(_read(sock, 4)[:3], "little"))
        caps = 1 | 1 << 9 | 1 << 15 | 1 << 19  # LONG_PASSWORD, PROTOCOL_41, SECURE_CONNECTION, PLUGIN_AUTH
        body = struct.pack("<IIB23x", caps, 1 << 24, 45) + user.encode() + b"\0\0" + b"dbspecs_none\0"
        sock.sendall(len(body).to_bytes(3, "little") + b"\x01" + body)
        answer = _read(sock, int.from_bytes(_read(sock, 4)[:3], "little"))
    if answer[0] == 0xFF:
        text = answer[3:].decode("utf-8", "replace")
        raise LoginError(int.from_bytes(answer[1:3], "little"), text[6:] if text[:1] == "#" else text)
    if answer[0] == 0xFE:
        return answer[1:].split(b"\0")[0].decode() or "mysql_old_password"
    raise ConnectionError(f"no method switch: {answer[:20].hex()}")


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
        nonce, first, status = base64.b64encode(os.urandom(18)).decode(), "", {}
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
            if code == 3:
                answer = password.encode() + b"\0"
            elif code == 5:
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
            elif code in (0, 12):  # logged in; the server's signature (the test servers are trusted)
                continue
            else:
                raise ConnectionError(f"authentication request {code} is not implemented here")
            sock.sendall(b"p" + struct.pack("!i", len(answer) + 4) + answer)


def direct_tls(server, alpn: str) -> bool:
    """TLS from the first byte, with the protocol's ALPN name."""
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.set_alpn_protocols([alpn])
    try:
        with _open(server) as sock, ctx.wrap_socket(sock) as tls:
            return tls.selected_alpn_protocol() == alpn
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


def _add_charsets():
    """Character sets the server refuses and the driver therefore does not know (test: the refusal)."""
    from pymysql import charset

    class Refused(charset.Charset):
        encoding = "utf8"  # of the user name

    if charset.charset_by_name("ucs2") is None:
        charset._charsets.add(Refused(35, "ucs2", "ucs2_general_ci", True))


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
        if "charset" in kw:
            _add_charsets()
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


# --- logins with one method -------------------------------------------------------------------------------------------
#
# The outcome is a state and its reason, so that `partial` and `unsupported` need the right reason, not just a failure:
# works (logged in), asked (the server asks for the method, the test clients do not have it), refused (the account exists,
# the server refuses the login), disabled (the plugin is there but off, or not allowed), absent (no such plugin), skip.

USER = "dbspecs_auth"
SECRET = "dbspecs-Auth1"
# server plugin of a method where the name differs; library that brings it (MariaDB)
PLUGINS = {"client_ed25519": "ed25519"}
LIBRARIES = {"client_ed25519": "auth_ed25519", "parsec": "auth_parsec", "caching_sha2_password": "auth_mysql_sha2",
             "sha256_password": "auth_mysql_sha2"}
MYSQL_METHODS = {"mysql": ("mysql_native_password", "mysql_old_password", "sha256_password", "caching_sha2_password"),
                 "mariadb": ("mysql_native_password", "mysql_old_password", "sha256_password", "caching_sha2_password",
                             "client_ed25519", "parsec")}
# stored secrets for MariaDB before 10.4, which has no USING PASSWORD()
OLD_SECRETS = {"mysql_old_password": "5d2e19393cc5ef67", "client_ed25519": "ZIgUREUg5PVgQ6LskhXmO+eZLS0nC8be6HPjYWR4YJY"}
PASS = {"supported": ("works", "asked"), "partial": ("refused", "disabled"), "unsupported": ("absent",)}


def _admin(server):
    """A test connection without TLS (MariaDB ends a TLS session after INSTALL SONAME of the sha2 plugin)."""
    from .servers import DATABASE

    return session(server, "mysql", {"database": DATABASE}, tls=False)


def _mysql_account(server, method: str) -> list[str]:
    from .specs import in_range

    plugin = PLUGINS.get(method, method)
    if not in_range(server.version, {"since": {"mysql": "5.7"}.get(server.engine, "10.4")}):
        if method == "mysql_native_password":
            return [f"CREATE USER {USER}@'%' IDENTIFIED BY '{SECRET}'"]
        if server.engine == "mysql":
            return [f"CREATE USER {USER}@'%' IDENTIFIED WITH {plugin}"]
        return [f"CREATE USER {USER}@'%' IDENTIFIED VIA {plugin} USING '{OLD_SECRETS[method]}'"]
    if server.engine == "mariadb":
        return [f"CREATE USER {USER}@'%' IDENTIFIED VIA {plugin} USING PASSWORD('{SECRET}')"]
    return [f"CREATE USER {USER}@'%' IDENTIFIED WITH {plugin} BY '{SECRET}'"]


def _mysql_method(server, method: str) -> tuple[str, str]:
    plugin, library, installed = PLUGINS.get(method, method), None, False
    if server.engine == "mariadb":
        library = LIBRARIES.get(method)
    admin = _admin(server)
    try:
        with admin.cursor() as cur:
            def status():
                cur.execute("SELECT plugin_status FROM information_schema.plugins WHERE plugin_name = %s", (plugin,))
                return (cur.fetchone() or [None])[0]

            try:
                if status() is None and library:
                    try:
                        cur.execute(f"INSTALL SONAME '{library}'")
                        installed = True
                    except Exception as exc:
                        return ("disabled" if "maturity" in str(exc) else "absent"), str(exc)
                if status() is None:
                    return "absent", "no such plugin"
                if status() != "ACTIVE":
                    return "disabled", f"plugin {status()}"
                for sql in _mysql_account(server, method):
                    cur.execute(sql)
                try:
                    try:
                        asked = mysql_asked(server, USER)
                    except LoginError as exc:
                        return "refused", str(exc)
                    if asked != method:
                        return "other", f"the server asks for {asked}"
                    try:
                        session(server, "mysql", {}, user=USER, password=SECRET).close()
                        state = "works", ""
                    except Exception as exc:
                        code = server.error_info(exc)[0]
                        state = ("asked", "the test client does not have it") if code in (None, 2059) else ("refused", f"error {code}")
                    if installed and state[0] != "refused":
                        return "installed", f"{state[0]} after INSTALL SONAME"
                    return state
                finally:
                    cur.execute(f"DROP USER {USER}@'%'")
            finally:
                if installed:
                    cur.execute(f"UNINSTALL SONAME '{library}'")
    finally:
        admin.close()


def _postgresql_method(server, method: str) -> tuple[str, str]:
    configured = bool(server.target.get("tls"))  # its pg_hba.conf has an account per method
    if method not in ("md5", "scram-sha-256") and not (configured and method in ("trust", "password", "cert")):
        return "skip", "needs its own line in pg_hba.conf" if method in ("trust", "password", "cert") else "no server for it"
    user = f"dbspecs_{method}" if configured and method != "scram-sha-256" else USER
    from .servers import DATABASE

    admin = server.connect()
    try:
        with admin.cursor() as cur:
            cur.execute(f"SET password_encryption = '{method if method == 'md5' else 'scram-sha-256'}'")
            cur.execute(f"CREATE ROLE {user} LOGIN PASSWORD '{SECRET}'")
            try:
                if method == "cert":  # without a certificate the server must refuse; a login needs one the server's CA signed
                    try:
                        session(server, "postgresql", {}, tls=True, user=user, password=SECRET).close()
                    except Exception as exc:
                        return ("asked", "") if "client certificate" in str(exc) else ("other", str(exc))
                    return "other", "logged in without a certificate"
                asked = postgresql_greeting(server, user)["method"]
                if asked != method:
                    return "refused", f"the server asks for {asked}"
                postgresql_login(server, user, SECRET, {"database": DATABASE})
                return ("installed" if configured and method in ("password", "md5", "trust") else "works"), ""
            finally:
                cur.execute(f"DROP ROLE {user}")
    finally:
        admin.close()


def check_method(server, protocol: str, method: str) -> tuple[str, str]:
    """(state, reason) of a login with the method; test accounts and plugins are removed again."""
    try:
        if protocol == "mysql" and method in MYSQL_METHODS.get(server.engine, ()):
            return _mysql_method(server, method)
        if protocol == "mysql" and method == "mysql_native_password":  # Manticore, Sphinx: no accounts by default
            if mysql_greeting(server)["method"] not in (method, None):
                return "other", "the greeting names another method"
            session(server, protocol, {}).close()
            return "works", ""
        if protocol == "postgresql":
            return _postgresql_method(server, method)
        if protocol == "tds" and method == "sql-login":
            tds_login(server, *_accounts(server), {})
            return "works", ""
    except Exception as exc:
        return "error", f"{type(exc).__name__}: {exc}"
    return "skip", "no server or client for it"


# --- refused connections ----------------------------------------------------------------------------------------------

_USER_AT = f"{USER}@'%'"
# (engine, case): statements that make the account, the statement that drops it, what the login does
_MY = f"CREATE USER {_USER_AT} IDENTIFIED BY '{SECRET}'"
REFUSALS = {
    ("mysql", "account-locked"): ([_MY, f"ALTER USER {_USER_AT} ACCOUNT LOCK"], {}),
    ("mysql", "password-expired"): ([_MY, f"ALTER USER {_USER_AT} PASSWORD EXPIRE"], {}),
    ("mysql", "tls-required-by-account"): ([_MY, f"GRANT USAGE ON *.* TO {_USER_AT} REQUIRE SSL"], {"tls": False}),
    ("mysql", "too-many-account-connections"): ([_MY, f"GRANT USAGE ON *.* TO {_USER_AT} WITH MAX_USER_CONNECTIONS 1"], {"twice": True}),
    ("mysql", "database-denied"): ([_MY], {"params": {"database": "mysql"}}),
    ("mysql", "client-certificate-required"): ([_MY, f"GRANT USAGE ON *.* TO {_USER_AT} REQUIRE X509"], {}),
    ("postgresql", "account-locked"): ([f"CREATE ROLE {USER} NOLOGIN PASSWORD '{SECRET}'"], {}),
    ("postgresql", "password-expired"): ([f"CREATE ROLE {USER} LOGIN PASSWORD '{SECRET}' VALID UNTIL '2020-01-01'"], {}),
    ("postgresql", "too-many-account-connections"): ([f"CREATE ROLE {USER} LOGIN PASSWORD '{SECRET}' CONNECTION LIMIT 0"], {}),
    ("postgresql", "tls-required-by-server"): ([f"CREATE ROLE dbspecs_tls LOGIN PASSWORD '{SECRET}'"], {"user": "dbspecs_tls"}),
    ("sqlserver", "account-locked"): ([f"CREATE LOGIN {USER} WITH PASSWORD = '{SECRET}'", f"ALTER LOGIN {USER} DISABLE"], {}),
    ("sqlserver", "password-expired"): ([f"CREATE LOGIN {USER} WITH PASSWORD = '{SECRET}' MUST_CHANGE, CHECK_EXPIRATION = ON"], {}),
    ("sqlserver", "database-denied"): ([f"CREATE LOGIN {USER} WITH PASSWORD = '{SECRET}'"], {"params": {"database": "dbspecs"}}),
}


def provoke(server, protocol: str, case: str) -> tuple[bool, object]:
    """(True, error code or None) of a login the case must refuse; (False, reason) when it cannot be provoked here."""
    from .servers import DATABASE
    from .specs import in_range

    entry = REFUSALS.get(("mysql" if protocol == "mysql" and server.engine in ("mysql", "mariadb") else server.engine, case))
    if entry is None:
        return False, "not provoked: needs other server settings"
    if case == "tls-required-by-server" and not server.target.get("tls"):
        return False, "not provoked: needs a server with TLS"
    setup, how = entry
    if protocol == "mysql" and in_range(server.version, {"since": {"mysql": "5.7"}.get(server.engine, "10.2")}):
        setup = [re.sub(r"^GRANT USAGE ON \*\.\* TO", "ALTER USER", sql) for sql in setup]  # 8.0 has no such GRANT
    user = how.get("user", USER)
    admin = _admin(server) if protocol == "mysql" else server.connect()
    held = []
    try:
        with admin.cursor() as cur:
            created = False
            try:
                for sql in setup:
                    cur.execute(sql)
                    if not created and how.get("tls") is False and mysql_greeting(server)["tls"]:
                        # caching_sha2_password: without TLS only a password the server has cached can be checked
                        session(server, protocol, {}, tls=True, user=user, password=SECRET).close()
                    created = True
                try:
                    if protocol == "postgresql":
                        postgresql_login(server, user, SECRET, {"database": DATABASE})
                    elif protocol == "tds":
                        tds_login(server, user, SECRET, how.get("params", {}))
                    else:
                        for _ in range(2 if how.get("twice") else 1):
                            held.append(session(server, protocol, how.get("params", {}), tls=how.get("tls"), user=user, password=SECRET))
                        if case == "password-expired":  # MariaDB lets the session in and refuses its first statement
                            _first(held[0], "SELECT 1")
                    return True, None
                except LoginError as exc:
                    return True, exc.code
                except Exception as exc:
                    return True, server.error_info(exc)[0]
                finally:
                    for conn in held:
                        conn.close()
            finally:
                if created:
                    cur.execute({"mysql": f"DROP USER {_USER_AT}", "tds": f"DROP LOGIN {user}"}.get(protocol, f"DROP ROLE {user}"))
    finally:
        admin.close()


def _verify(conn, verify: dict) -> str | None:
    with conn.cursor() as cur:
        for sql in verify.get("before", []):
            cur.execute(sql)
    return _first(conn, verify["sql"])


def _effect_problems(server, pid: str, param: dict) -> list[str]:
    """What a connection with the example shows, against `effect`."""
    from .servers import DATABASE

    effect, verify, problems = param["effect"], param.get("verify"), []
    if "example" in param:
        try:
            params = {param["id"]: param["example"]}
            if server.engine in ("mysql", "mariadb"):  # `before` may need a database
                params.setdefault("database", DATABASE)
            with session(server, pid, params) as conn:
                got = _verify(conn, verify) if verify else None
            if effect == "refused":
                problems.append(f"{param['example']}: the server takes it, expected a refusal")
            elif verify:
                want = verify.get("returns", param["example"])
                if got != want:
                    problems.append(f"{param['example']}: {verify['sql']} gives {got!r}, expected {want!r}")
                if effect == "ignored" and got == param["example"]:
                    problems.append(f"{param['example']} takes effect, expected none")
                if effect == "used" and not param.get("rejects"):
                    params.pop(param["id"])
                    with session(server, pid, params) as conn:  # the same answer without the parameter shows nothing
                        if _verify(conn, verify) == got:
                            problems.append(f"{verify['sql']} gives {got!r} without the parameter too")
        except Exception as exc:
            if effect != "refused":
                problems.append(f"{param['example']}: {type(exc).__name__}: {exc}")
    return problems


def run_connect(specs, server, report):
    """Results `<protocol>.greeting`, `.tls`, `.direct-tls`, `.authentication.<method>`, `.parameter.<id>`, `.refusal.<case>`
    for every protocol profile with `connection`; what cannot be tried here is a `skip` with the reason."""
    from .runner import Result
    from .specs import in_range, statement_for

    def add(name: str, problems: list[str], detail: str = "", skip: bool = False):
        report.add(Result(server.target["id"], server.version, "connect", name,
                          "fail" if problems else "skip" if skip else "pass", "; ".join(problems) or detail))

    configured = bool(server.target.get("tls"))
    for prof in specs.get("engine", server.engine)["protocols"]:
        spec = prof.get("connection")
        if not spec:
            continue
        pid = prof["id"]
        wire = specs.get("protocol", pid)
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
        if offered is None:
            problems.append("tls_offered says nothing about this version")
        else:
            expected = {"by-default": True, "never": False}.get(offered["offered"], configured)
            if greeting["tls"] != expected:
                problems.append(f"TLS offered: {greeting['tls']}, expected {expected}")
        if "capabilities" in greeting:
            missing = sorted(set(prof.get("handshake", {}).get("capabilities", [])) - set(greeting["capabilities"]))
            if missing:
                problems.append(f"does not announce {', '.join(missing)}")
        add(f"{pid}.greeting", problems, f"method {greeting['method']}, TLS {'yes' if greeting['tls'] else 'no'}")
        # sessions with and without TLS
        if greeting["tls"]:
            q, problems = spec.get("tls_query"), []
            for tls in (False, True):
                try:
                    with session(server, pid, {}, tls=tls) as conn:
                        value = _first(conn, q["sql"], q["column"]) if q else None
                    if q and bool(re.search(q["encrypted"], value or "")) != tls:
                        problems.append(f"TLS {'on' if tls else 'off'}: tls_query gives {value!r}")
                except Exception as exc:
                    problems.append(f"TLS {'on' if tls else 'off'}: {type(exc).__name__}: {exc}")
            add(f"{pid}.tls", problems)
        else:
            add(f"{pid}.tls", [], "the server has no TLS", skip=True)
        alpn = wire["connection"]["tls"].get("direct_alpn")
        if alpn:
            direct, works = statement_for(spec.get("direct_tls", []), server.version), direct_tls(server, alpn)
            status = direct["status"] if direct else "unknown"
            want = configured and status in ("supported", "partial")
            add(f"{pid}.direct-tls", [f"TLS without a request: {works}, expected {want} ({status})"] if works != want else [],
                f"{'works' if works else 'refused'}")
        # methods
        for method in wire.get("authentication", []):
            st = statement_for(method["engines"].get(server.engine, []), server.version)
            if not st or st["status"] == "unknown":
                continue
            state, reason = check_method(server, pid, method["id"])
            allowed = PASS[st["status"]]
            if st["status"] == "partial" or configured:  # after INSTALL SONAME, or with a line in pg_hba.conf
                allowed = (*allowed, "installed")
            name, ok = f"{pid}.authentication.{method['id']}", state in allowed
            text = f"{state}: {reason}" if reason else state
            add(name, [] if ok or state == "skip" else [f"{text}; expected {st['status']}"], text, skip=state == "skip")
        # parameters
        for param in spec["parameters"]:
            if not in_range(server.version, param):
                continue
            problems = _effect_problems(server, pid, param)
            for rej in param.get("rejects", []):
                if in_range(server.version, rej):
                    code = refusal(server, pid, param["id"], rej["value"])
                    if code not in (rej["code"], *rej.get("also", [])):
                        problems.append(f"{rej['value']}: error {code}, expected {rej['code']}")
            tried = "example" in param or any(in_range(server.version, r) for r in param.get("rejects", []))
            add(f"{pid}.parameter.{param['id']}", problems, "" if tried else "not tried: no example", skip=not tried)
        # refusals
        cases: dict[str, list[dict]] = {}
        for ref in spec.get("refusals", []):
            if in_range(server.version, ref):
                cases.setdefault(ref["case"], []).append(ref)
        for case, refs in cases.items():
            tried, code = provoke(server, pid, case)
            codes = [r.get("code") for r in refs]
            add(f"{pid}.refusal.{case}", [f"error {code}, expected {codes}"] if tried and code not in codes else [],
                f"error {code}" if tried else code, skip=not tried)
