# Server errors and statement classification

- Status: Accepted (2026-12-14)
- Date: 2026-12-13
- Deciders: Harald Lapp (project owner)
- Requested by: libdbspec, roadmap step 3 (statements and server errors)
- Roadmap items: `errors.location-patterns`, `errors.catalogue`, `syntax.statement-classification`

## Context

Three small data steps a client wants early, independent of complete grammars:

1. **Where the server says the error is.** MySQL / MariaDB quote the rest of the statement after `near '` and give a
   line; PostgreSQL sends a character position (`P` field) and an internal position for SQL functions; SQL Server
   reports a line per batch; SQLite reports `near "x": syntax error` with no position. A client wants a range in the
   statement it sent.
2. **What kind of error it is.** Reconnect on connection lost, offer retry on deadlock, show "duplicate key" without
   a table of numbers per engine.
3. **What kind of statement it is.** Result tab or "n rows affected", whether to wrap in a transaction, implicit
   commit, session change (`USE`, `SET`). And for the syntax check, whether a grammar exists for it.

None of this is in the specs. Error codes are partly in the protocols (the error packet / `ErrorResponse` / TDS
`ERROR` token carry them) but not their meaning.

## Proposed shape

**Location patterns** (`errors/<engine>.yaml`, section `location`): a list of rules, each with the error codes it
applies to (or any), a regex over the message (portable subset, README "Regular expressions", positional groups
defined per rule kind) and a `kind` that says how a match becomes a range:

- `near-text`: group 1 is the text from the error on (possibly truncated, MySQL cuts at 80 characters); find it in the
  statement, starting at the line of group 2 if present;
- `position`: a 1-based character offset (PostgreSQL `P`, sent as a field, not in the message: `source: field`);
- `line`: a line number of the batch;
- `near-token`: a token text (SQLite), which may occur more than once - the answer is a range only if it is unique.

**Error catalogue** (`errors/<engine>.yaml`, section `codes`): number or SQLSTATE, symbolic name as the engine names
it (`ER_DUP_ENTRY`, `unique_violation`, `SQLITE_CONSTRAINT_UNIQUE`), class from a fixed list (`connection-lost`,
`deadlock`, `lock-timeout`, `duplicate-key`, `foreign-key`, `permission`, `syntax`, `unknown-object`, `timeout`,
`out-of-memory`, `read-only`, `other`) and `retry: true` where a retry of the transaction can succeed. Versions as
usual. A short description in our own words is optional.

**Statement classification** (`statements/<dialect>.yaml` or a field of the syntax specs): rules from the first
words (after comments, labels, `WITH ...` and executable-comment markers) to a class id, the syntax spec id where
one exists (`dml.select`, `ddl.create-table`) and a class id for statements without a spec. Facts per class:
`returns_rows` (yes / no / depends: `EXPLAIN`, `CALL`, `RETURNING`), `writes`, `implicit_commit`,
`transactional`, `changes_session` (which setting or the current schema).

## How it is checked

- Locations: test cases provoke each error on every target (`tests/cases`, a new step kind `error` with the
  expected code, class and range). A pattern that does not match the observed message fails.
- Catalogue: names and numbers generated from the servers' own lists where possible (MySQL / MariaDB error headers at
  the release tag, PostgreSQL `errcodes.txt`, SQL Server `sys.messages`, SQLite's result codes); the classes that
  drive client behaviour (connection lost, deadlock, lock timeout) are provoked on the servers.
- Classification: every syntax example is classified as its spec; facts are checked by effect (`implicit_commit`:
  run inside a transaction and check `ROLLBACK` does not undo the work before it; `returns_rows`: column count of the
  result).

## Format and scope impact

New top-level sections `errors` and `statements`: additive. The location rule kinds and the class lists are
enums: new values later are breaking. Scope: error messages and classes are a new area; they are engine facts a
client needs and that can be checked on the servers, so they fit the project's rules.

## Decisions (2026-12-14)

1. **Localised messages**: patterns for the English messages only; with another `lc_messages` the location answers
   unknown (the code, and so the class, still works).
2. **Catalogue size**: every code with its symbolic name, generated from the servers' own sources; a class other than
   `other` only for the curated codes a client acts on, provoked on the servers.
3. **Classification**: its own section (`statements/<dialect>.yaml`); class ids are the syntax spec ids where one
   exists, so statements without a spec are covered too.
4. **Roadmap kind**: the roadmap gets its own kinds (`errors`, `catalogue`, `corpus`), added with the first item of
   each (see `README.md`).
5. **Facts that depend on settings**: variants with `when` conditions as in the lexical specs; without the setting a
   client answers `depends`.

## Open questions

1. MySQL and MariaDB messages are localised (`lc_messages`); patterns are written for English only and the location
   answers unknown otherwise?
2. The catalogue's size: all ~5000 MySQL / MariaDB codes and all SQL Server messages, or only the classes a client
   acts on with everything else `other`?
3. Classification as its own section, or a `classify` field on each syntax spec plus a list of statements without a
   spec? The second keeps one id per statement; the first covers statements no spec will ever describe.
4. Does the roadmap need an `errors` kind (see `docs/design/README.md`)?
5. Statement facts that depend on settings (`autocommit`, MySQL `implicit_commit` for `CREATE TEMPORARY TABLE`):
   modelled as `depends` with a note, or with `when` conditions like the lexical specs?

## Alternatives

- **Error classes from SQLSTATE alone**: PostgreSQL and SQL Server send SQLSTATE everywhere; MySQL often sends
  `HY000` for very different errors, so the number is needed.
- **Location in libdbspec code** per engine: engine knowledge in code (libdbspec ADR-0001).

## Implementation notes

**Location (2026-12-20, `errors.location-patterns`):** `errors/<engine>.yaml` with the section `location`
(README, "Server errors"); reference `tooling/dbspecs/errors.py`.

- Differences from the proposed shape:
  - The corpus is `tests/errors/` (as for split, highlight and completion), not a step kind in `tests/cases`.
  - The rule kinds are `near-text`, `near-token`, `position`, `end` (SQLite's "incomplete input"), `unterminated`
    (SQL Server's unclosed quotation mark) and `none` (a message without a location, Manticore's `near '(null)'`).
    There is no `line` kind: SQL Server's line is a filter for `near-token`. Marking a whole line was wrong for errors
    whose line is not the statement's, such as 2812.
  - The position is passed as the field `position`, the line as `line`; `source: field` is implied by the kind.
- Observations behind the rules (every target):
  - MySQL counts the line from the first line that is not blank (`lines_from`) and cuts the text after 80 bytes,
    even inside a character. MariaDB appends `...` to a cut text (`ellipsis`).
  - Manticore and Sphinx quote the rest from the last token they read. Sphinx sends a NUL at the end of the message.
  - SQL Server names the last token at the end of the input.
  - PostgreSQL's P field counts characters, and is one past the end for "at end of input".
- The roadmap got the kind `errors` (decision 4); `errors.catalogue` uses it.
- Audit (dist/audit/errors-location.md), worked in:
  - A cut text is searched by prefix only when the server can have cut it (`cut_after_bytes`, `ellipsis`); a
    PREPARE text otherwise matched the statement name. Up to three characters of a cut character are dropped.
  - Names are matched as whole qualified names (`name`), never by their last part, so `[a.b]` cannot hit `b`.
  - Lines end at LF only. A rule with `line: field` does not apply without a line (an error from a module).
  - MySQL strips a trailing `;` (`trailing`).
  - A PostgreSQL position inside a string (a function body) gives the token there.
  - Unterminated comments are ranges. Manticore and Sphinx "unexpected end of file" is the end.
  - New rules: SQL Server 113, 195, 209 and 4104; MySQL / MariaDB 1049 and 1305; SQLite "no such function" and
    "ambiguous column name".
  - Rules that match a name the message gives are marked `hint`, and `locate` says so. An error from a function,
    trigger, view or dynamic SQL can point at a same-named token, and nothing in the error tells the cases apart.
    SQL Server 2017 even sends errors from functions without a procedure name and with line 1.
  - `validate` replays the errors of the last test run against the current rules.
- For libdbspec: `locate_error` needs the fields, not only code and text: PostgreSQL's position, SQL Server's line,
  and whether the ERROR token named a procedure (then no line is passed). It also needs the session settings for
  the lexer, and its answer carries `hint`.
- Not done: a column for `errors/` in COVERAGE.md. The matrix is spec x engine, and the corpus result per target
  already shows in the verification results.

**Catalogue (2026-12-20, `errors.catalogue`):** generated `error-lists/<engine>/<version>.yaml` and the curated section
`classes` of `errors/<engine>.yaml` (README, "Error catalogue and classes"); reference `tooling/dbspecs/errorcodes.py`.

- Differences from the proposed shape:
  - The codes are not a `codes` section of `errors/<engine>.yaml` but generated lists per version, like the function
    lists, from the sources at the inventoried build commit (no server needed) and for SQL Server from sys.messages.
    The bundle merges them into `error_codes.<engine>` with version ranges.
  - The class list grew: `serialization` (PostgreSQL 40001, SQL Server 3960, SQLite SQLITE_BUSY_SNAPSHOT), `timeout`
    and `canceled` apart, `not-null`, `check`, `invalid-data`, `authentication`, `already-exists`,
    `out-of-resources` (memory, disk, connections). `retry` says what was rolled back: `statement` or `transaction`.
  - Rules match by codes, SQLSTATE prefixes, SQLite's extended codes and a message pattern, for codes that stand for
    different errors (PostgreSQL 57014, SQL Server 547, MySQL 1290, SQLite 1, Manticore / Sphinx 1064).
  - The MySQL / MariaDB lists include the client library's codes (`kind: client`): a lost connection is reported as
    2013 / 2006 by libmysqlclient and drivers modelled on it, not by the server.
- Observations (every target):
  - MySQL KILL QUERY does not fail `SLEEP()` (it returns 1); a statement waiting for a lock fails with 1317.
  - MariaDB answers NOWAIT with 1205, MySQL with 3572. MariaDB 12.2 and later name the value in 1290
    (`--read-only=ON`).
  - SQL Server answers KILL with 596 to the killed session; `SELEC 1` is a procedure call there (2812), not a syntax
    error.
  - PostgreSQL's lock timeout aborts the transaction like every error in a transaction block, so its `retry` is the
    transaction; MySQL / MariaDB 1205 and SQL Server 1222 end only the statement.
  - Manticore creates a missing table on INSERT (auto schema), so an unknown table there is only found by SELECT / DROP.
  - SQL Server errors of severity 20 and up end the connection whatever their number; the classes do not read the
    severity, the list carries each message's default.
- Rules without a scenario name their sources: out of resources everywhere, MySQL 3169 and 4031 (a client that reads
  4031 only with its next statement sees a closed connection), SQLite SQLITE_BUSY_SNAPSHOT, SQLITE_AUTH and
  SQLITE_INTERRUPT, the Manticore codes other than 1064.
- Sphinx 3 publishes no sources, so it has classes but no error list.
- For libdbspec: `classify(profile, code, message)` needs the message only for the pattern rules; the answer is the
  class, retry, and from the list name, SQLSTATE, severity and whether the code is the client library's.

**Classification (2026-12-20, `syntax.statement-classification`):** `statements/<engine>.yaml` (README, "Statement
classification"); reference `tooling/dbspecs/statements.py`.

- Differences from the proposed shape:
  - One file per engine, not per dialect: the facts (implicit commit, what fails in a transaction) belong to the
    engine.
  - Rules carry the facts, not classes: one class can have rules with different facts (MySQL `CREATE TEMPORARY TABLE`
    vs `CREATE TABLE`, `SELECT ... INTO`, `... RETURNING`). The match is word sequences with alternatives and a bounded
    gap, plus `contains` / `not_contains` words at depth 0.
  - `transaction` is one fact with six values instead of `implicit_commit` and `transactional`; `writes` says data or
    schema. No `when` conditions were needed: the settings that matter (MySQL `autocommit`) are `depends` with a note.
- Observations (every target):
  - MySQL / MariaDB: `SET TRANSACTION` fails while a transaction is open (not-allowed); `CHECK TABLE` commits,
    `CHECKSUM TABLE` does not; `LOCK TABLES` commits.
  - PostgreSQL: `SET TRANSACTION` works only before the transaction's first query (control); `SET` is rolled back;
    `DISCARD ALL`, `VACUUM`, `CREATE INDEX CONCURRENTLY`, `CREATE DATABASE` and `ALTER SYSTEM` refuse a transaction block.
  - SQL Server: DDL is rolled back; `CREATE DATABASE` refuses a transaction.
  - SQLite: `ATTACH` / `DETACH` work inside a transaction and survive ROLLBACK; `VACUUM` refuses one.
  - Manticore: a transaction holds one table, a statement on another table fails inside it; `TRUNCATE TABLE` and
    `SET autocommit = 1` commit it.
- Completeness: the alternatives of the inventory's statement productions (named per engine) must start with a word
  some rule starts with, and their leading words must classify; SQL Server, Manticore and Sphinx have no such
  productions.
- Audit (dist/audit/statements.md), worked in:
  - SQL Server units are batches: `batch` splits them at terminators outside BEGIN / CASE ... END blocks
    (`classify_unit`); CREATE PROCEDURE / VIEW / ... take the rest of the batch. Statements without a terminator
    between them stay one statement - T-SQL does not require one, and the words alone cannot split them reliably.
  - New match elements `<name>` and `<variable>` (SQL Server `SELECT @x = ...` returns no rows; a bare procedure name
    at the start of a batch is a call). A gap crosses `()` but not AS / CREATE, so `CREATE SCHEMA s CREATE VIEW ...`
    stays create-schema. `contains` follows a parenthesized query to its level (`(SELECT 1) UNION (SELECT 1) INTO @x`).
  - MariaDB `SET STATEMENT ... FOR` is a prefix; compound statements (`BEGIN NOT ATOMIC`, IF, CASE, loops) are their
    own rule.
  - The test proves more: a not-allowed statement must also succeed outside the transaction; an effect must count
    more than 0 right after the statement; `effect_session` counts session state (variables, temporary tables,
    cursors, settings) in the statement's own session after ROLLBACK.
- Observations of the audit work-in (every target):
  - MySQL / MariaDB `SET SESSION TRANSACTION` works inside a transaction (non-transactional); PURGE BINARY LOGS
    leaves the transaction open. An InnoDB temporary table survives ROLLBACK, its rows do not (MariaDB before 10.6
    too). START SLAVE without a master (MariaDB), START GROUP_REPLICATION without the plugin and an invalid BINLOG event
    fail before committing, so their implicit commit is not checked. `EXPLAIN ... INTO` needs 8.2 (8.0 rejects it).
    MariaDB rejects a label before a compound statement outside stored programs.
  - PostgreSQL: SET, SET search_path, SET SESSION CHARACTERISTICS, DECLARE CURSOR and DISCARD TEMP are rolled back;
    PREPARE is not. REINDEX SCHEMA, DROP INDEX / REINDEX CONCURRENTLY, ALTER DATABASE SET TABLESPACE and (before 12)
    ALTER TYPE ... ADD VALUE refuse a transaction block.
  - SQL Server: ALTER DATABASE SCOPED CONFIGURATION refuses a transaction (226); SET NOCOUNT and EXECUTE AS survive
    ROLLBACK; DISABLE TRIGGER is rolled back.
  - SQLite: ATTACH survives ROLLBACK, a view, trigger or DROP does not.
  - Manticore / Sphinx: a SELECT inside a transaction does not see the transaction's own changes.
- For libdbspec: `classify(profile, statement)` returns class, rule and the facts, and the offset of the main
  statement (after the WITH clause); a client decides result tab vs. affected rows from `rows`, whether it may wrap
  a statement from `transaction`.
