# Connection parameters, authentication and TLS

- Status: Accepted (2026-12-29), implemented with format 14
- Date: 2026-12-29
- Deciders: the owner
- Requested by: nobody yet (roadmap item of this project; libdbspec has not asked for it)
- Roadmap items: `connection-parameters`

## Context

A client that opens a connection needs to know, before any SQL runs: which fields its connection form offers, which
authentication methods it must implement for an engine and version, whether the server takes TLS, and what a failed
login means. Today the bundle has the default port, free text in `handshake` (filled for Manticore and Sphinx only) and
an empty `authentication` list in `schemas/protocol.schema.json` that no file uses.

What the servers do, observed on 2026-12-29 with a raw socket and with pymysql / psycopg / pymssql, official images
with default settings (only these versions; the boundaries between them are not known yet):

| Server | TLS offered | Method offered first | Other |
|---|---|---|---|
| MySQL 5.6.51 | no | `mysql_native_password` | has `mysql_old_password`, `sha256_password` |
| MySQL 5.7.44 | yes | `mysql_native_password` | |
| MySQL 8.4.13 | yes | `caching_sha2_password` | `mysql_native_password` is there but disabled |
| MySQL 9.7.4 | yes | `caching_sha2_password` | `mysql_native_password` is gone |
| MariaDB 10.2.44, 10.6.28 | no | `mysql_native_password` | version text starts with `5.5.5-` |
| MariaDB 11.4.13 | yes | `mysql_native_password` | version text without the prefix |
| PostgreSQL 11.16 | no (`N`) | md5 | protocol 3.2 is negotiated down to 3.0 |
| PostgreSQL 18.7 | no (`N`) | SCRAM-SHA-256 | accepts protocol 3.2 |
| SQL Server 2022 | yes | SQL login | a client that offers no encryption logs in without it |
| Manticore 32.1.3, Sphinx 3.9.1 | no | `mysql_native_password` | no real authentication by default |

All certificates seen are self-signed, so a client that verifies them fails with default images. Session parameters sent
while connecting work and can be read back with a query: the database, the character set, `application_name` (cut to 63
bytes) and `options` in PostgreSQL, the application name in SQL Server, connection attributes in MySQL (not readable in
MariaDB with default settings, where performance_schema is off).

## Proposed shape

**Protocol** (`protocols/<id>.yaml`), what the wire format allows:

- `connection.parameters`: `id` (neutral: `user`, `password`, `database`, `application-name`, `charset`, `options`, ...),
  `type`, `required`, `wire` (the field or key that carries it), `max_bytes`, notes.
- `connection.tls`: how TLS starts (`in-handshake` for mysql, `request` for postgresql, `prelogin` for tds) and the
  neutral modes with their meaning:

  | Mode | Encrypted | Certificate checked | Falls back to plain text |
  |---|---|---|---|
  | `disable` | no | - | - |
  | `prefer` | if offered | no | yes |
  | `require` | yes | no | no |
  | `verify-ca` | yes | issuer | no |
  | `verify-full` | yes | issuer and host name | no |

- `authentication`: the existing list, with `id`, `engines` (versioned support) and a new `secret`: how the password
  travels (`challenge`, `cleartext`, `cleartext-or-rsa`), so that a client can refuse it without TLS.

**Engine profile** (`engines/<id>.yaml`, `protocols[]`), what an engine does with it, all entries with `since` / `until`:

- `connection.parameters`: `id`, `support`, `verify` (a query that returns the value) and `rejects` (the error for a bad
  value, for example MySQL 1049 for an unknown database).
- `connection.default_authentication` and `connection.tls_offered` (`by-default`, `when-configured`, `never`). They replace
  the free text `auth_plugins` and `tls` in `handshake`.

`dbspecs show connection -e mysql -v 8.4` prints the resolved answer.

## How it is checked

A new result kind `connect` in `dbspecs test`, for every target except SQLite:

1. Read the server's first answer with a raw socket: offered method, TLS yes / no, capability flags.
2. Open a connection for every parameter and compare the `verify` query with the value sent.
3. Open connections that must fail (unknown database, wrong password, unknown parameter) and compare the error with
   `rejects` and its error class.
4. Authentication methods other than the default: create a test user with the method, log in, drop the user. Where the
   test driver does not implement a method, the entry is `evidence: docs`.

That is about ten short connections per target. TLS that is off by default (PostgreSQL, older MariaDB) needs a server
started with a certificate: one extra target per engine with a throwaway certificate made when the image is built.

## Format and scope impact

- `BUNDLE-FORMAT.md` entry. New fields only add; removing `handshake.auth_plugins` and `handshake.tls` is breaking, so
  `FORMAT_VERSION` goes to 14.
- Out of scope: Unix sockets and named pipes, Kerberos / LDAP / Entra ID beyond their name (no test server), connection
  pools, and the option names of client libraries.

## Decisions

1. **Option names of client libraries** (`sslmode=verify-full`, `Encrypt=strict`) stay out. They belong to a library and
   its version, not to the server; the neutral modes are enough for a client to map them itself.
2. **Consumer**: the connection dialog of QueryMole. libdbspec has not asked for the data.

## What the implementation changed

- `support` of a parameter became `effect` (`used`, `ignored`, `refused`): Manticore and Sphinx accept nearly everything
  without using it, which is neither supported nor unsupported.
- `secret` has three more values: `token`, `none` and `weak-challenge` (a listener can guess the password offline:
  `mysql_native_password`, `md5`).
- `tls_query`, `direct_tls` and `refusals` are new: whether a session is encrypted, TLS without a request, and why a
  well-formed connection is refused.
- The servers with a certificate are targets with `role: connect`; PostgreSQL has two (16 and 18), because TLS without a
  request exists from 17 on. Their `pg_hba.conf` has an account per method.
- A failed login is no proof of `partial` or `unsupported`: the check looks at the reason (plugin absent, disabled, login
  refused, works after INSTALL SONAME), and a parameter is compared with a session without it.
- Observed on all server targets: the boundaries are MySQL 5.7 (TLS), 8.0 (`caching_sha2_password`), 8.4 and 9.0
  (`mysql_native_password` disabled, gone), MariaDB 11.4 (TLS), 11.4.9 / 11.8.4 / 12.1 (`caching_sha2_password` as a
  plugin) and PostgreSQL 14 (SCRAM in the official image).

## Known limits

- Methods without a server or client here (PAM, LDAP, Kerberos, WebAuthn, OpenID Connect, GSSAPI, OAuth, Windows, Entra)
  are documented, seen as a plugin file, or `unverified`; their entries say so in `sources`, the test reports `skip`.
- `compression`, `local-files`, `expired-password`, `attributes` and `host-name` were observed by hand, `read-only-intent`
  and `new-password` are `unverified`.
- Refusals that need server-wide settings (too many connections, host, TLS for everyone) were observed, not automated.
- Authentication of Manticore (`auth = 1`) and Sphinx 3 (`auth_users`) is in notes: the targets run without it.

## Alternatives

- Only fill the existing free text fields: cheap, but a client cannot evaluate them and nothing tests them.
- Describe every client library's connection string: large, changes with each driver release, not testable here.
