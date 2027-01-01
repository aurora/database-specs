# database-specs

Machine-readable, versioned specifications of SQL engines (MySQL, MariaDB, PostgreSQL, SQL Server, SQLite, Manticore, Sphinx so far)
for database clients: lexical rules, wire-protocol type codes, capabilities, introspection
queries, client operations and curated statement syntax. Implementation-agnostic: nothing in
here may depend on a particular client, language or driver. Content is written in English.

## Look things up with `dbspecs show`, not by reading YAML

Version resolution has rules that are easy to get wrong by hand (`since` inclusive, `until`
exclusive, last matching entry wins, missing = `unknown`). `dbspecs show` applies them:

```bash
uv run dbspecs show profile -e mariadb -v 11.4                 # everything for one server version
uv run dbspecs show capability returning -e mysql -v 8.0.13
uv run dbspecs show query list-indexes -e postgresql -v 16       # contract + exact SQL variant
uv run dbspecs show query list-columns -e manticore -v 13 --param schema=Manticore --param table=t --rows raw.json --json
                                                                  # rendered SQL + placeholders, transformed raw rows
uv run dbspecs show operation change-column-type -e mysql -v 8.4
uv run dbspecs show operation cancel-query -e postgresql -v 16 --param session_id=7 --param terminate=true --json
                                                                  # rendered statements
uv run dbspecs show syntax create-index -e mysql -v 5.7 --sql "CREATE INDEX i ON t ((a+1))"
uv run dbspecs show keywords rank -e mysql -v 8.0.30              # is a word reserved? (or the full lists)
uv run dbspecs show tokens -e mysql -v 8.4 --setting sql_mode=ANSI_QUOTES --sql 'SELECT "a"'   # reference lexer
uv run dbspecs show split -e postgresql -v 16 --file script.sql   # statements / batches a client sends
uv run dbspecs show highlight -e mysql -v 8.4 --sql 'SELECT `a`'  # token classes (README, "Highlighting")
uv run dbspecs show types -e mysql -v 8.4                         # data types, spellings, CAST support
uv run dbspecs show functions string_agg -e postgresql -v 16       # built-in functions with signatures
uv run dbspecs show objects pg_locks -e postgresql -v 16  # system tables, views, procedures with columns / parameters
uv run dbspecs show complete -e mysql -v 8.4 --sql 'SELECT o.| FROM orders o'   # completion at the | (README, "Completion")
uv run dbspecs show diagnose -e mysql -v 8.4 --sql 'SELECT a FROM t WHERE'   # syntax check: status, range, expected tokens (README, "Syntax diagnostics")
uv run dbspecs show errors -e postgresql -v 17 --sql 'SELECT 1 FORM t' --param code=42601 --param position=15   # where a server error points
uv run dbspecs show errors -e mysql -v 8.4 --param code=1213     # an error's name and class (deadlock, retry the transaction)
uv run dbspecs show statement -e mysql -v 8.4 --sql 'CREATE TABLE t (a INT)'   # class and facts (rows, implicit commit, ...)
uv run dbspecs show connection -e mysql -v 8.4                    # authentication, TLS and parameters of a connection (README, "Connecting")
uv run dbspecs show list                                          # all ids
```

Add `--json` for machine-readable output. Exit code 3 = the query has no variant for that
version (a documented gap, see `gaps`).

## Commands

```bash
uv run dbspecs validate     # schemas, cross references, offline grammar/example checks - run after every change
uv run dbspecs test         # real servers in containers (docker/podman); ~15 min for all targets
uv run dbspecs test --target mariadb-10.6 --target postgresql   # subset: target id or engine
uv run dbspecs test --target manticore --extended  # include tier: extended targets (older versions)
uv run dbspecs test --target mariadb-10.3.17 --full   # whole suite on a role: boundary target (default: its boundary specs only)
uv run dbspecs test --extended -j 4 --only syntax:dml.update   # one spec on every target, in parallel (minutes)
uv run dbspecs test --extended -j 4 --only query:introspection.list-columns   # the test cases using a query / operation
uv run dbspecs test --extended -j 4 --resume   # continue an interrupted run (same --only / --extended): skips finished targets
uv run dbspecs test --extended -j 4 --no-cache   # syntax answers are cached per server (7 days); this sends every example again
uv run dbspecs build        # dist/db-specs.json + dist/syntax/ (railroad diagrams)
uv run dbspecs keywords     # regenerate keywords/<engine>/<version>.yaml from the test targets
uv run dbspecs types --extended --target mysql   # regenerate type-lists/<engine>/<version>.yaml (after editing types/)
uv run dbspecs functions --extended --target postgresql   # regenerate function-lists/<engine>/<version>.yaml
uv run dbspecs objects --extended --target sqlserver      # regenerate object-lists/<engine>/<version>.yaml (system tables, views, procedures)
uv run dbspecs name-roles --target mysql   # regenerate tests/name-roles/<engine>.yaml (after changing roles; read what it prints)
uv run dbspecs error-codes --extended --target mysql      # regenerate error-lists/<engine>/<version>.yaml (sources; SQL Server: server)
uv run dbspecs coverage     # COVERAGE.md + dist/coverage.html (also written after every test run)
uv run dbspecs inventory --target manticore --extended   # inventory/<engine>/<version>.yaml from each server's sources (all engines)
uv run dbspecs inventory-diff manticore 27.1.5 28.4.4    # grammar items added (+) / removed (-) between versions
```

## Layout

- `engines/`, `protocols/`, `lexical/`: one YAML per engine / wire protocol / dialect. An engine lists
  its protocols as profiles (`protocols: [{ id: mysql, default_port: 9306, handshake, type_mapping,
  type_probe }]`): the wire format stays shared, engine differences live in the profile, and
  `type_probe` verifies the type codes / flags on every test target. What a client can send while it connects is in the
  protocol (`connection`, `authentication`), what an engine does with it in the profile's `connection` (README, "Connecting").
- `capabilities/<area>/<name>.yaml`: id = `<area>.<name>`, versioned support + executable probes.
- `operations/<area>/<name>.yaml`: SQL templates for things a client generates.
- `queries/<area>/<name>/`: `query.yaml` (contract) + one `.sql` per engine/version variant.
- `syntax/<area>/<name>/`: `syntax.yaml` (examples) + `<engine>.ebnf`.
- `COVERAGE.md` (generated, checked in): matrix spec x engine - tested / partial / documented /
  not applicable / missing. `roadmap.yaml`: planned specs that do not exist yet.
- Engines without catalog views (Manticore: SHOW / DESCRIBE only) map engine-native result
  columns to the query contract with a variant `transform` (+ `inline_parameters` for names that
  cannot be placeholders, `extra_columns` for engine-specific data). Languages embedded in string
  literals (the MATCH() query of Manticore / Sphinx) are syntax specs with `wrap` and their own
  tokenizer lexical (`lexical: fulltext-query`), referenced from the engine lexical spec's
  `embedded_languages`.
- `inventory/<engine>/<version>.yaml` (generated): everything the engine has - keywords and grammar
  forms from its parser sources at the build commit, plus the built-in function table (`func:`) and the manual's reference index
  (MySQL / MariaDB: sql_yacc.yy (MariaDB: its default-mode %ifdef branch) / sql_hints.yy / lex.h / item_create.cc at the release tag, topics of the server's HELP tables as
  `help:` items; PostgreSQL: gram.y / kwlist.h, the PL/pgSQL grammar, the SQL command reference pages and the server's
  pg_catalog functions / types; SQLite: the Lemon grammar parse.y / mkkeywordhash.c and pragma_function_list / pragma_pragma_list; SQL Server (no published
  grammar): the reserved-keyword page and file names of the T-SQL reference plus the server's system objects, types and
  sp_configure options; keywords with a `group` (function, hint, plpgsql) are not SQL keywords and stay out of the keyword lists).
  `scope/<engine>.yaml` classifies every item (covered by specs / planned in the roadmap / open /
  out-of-scope with a reason); `validate` fails on unclassified items. `/audit-inventory <engine>`
  runs an independent review in a fresh subagent and writes `dist/audit/`.
- `keywords/<engine>/<version>.yaml`: generated keyword lists (never edit by hand; `test` fails
  when a stored list no longer matches its server version).
- `types/<engine>.yaml` (curated data types) and `type-lists/<engine>/<version>.yaml` (generated by `dbspecs types`:
  the spellings each server accepts and the type it reports; never edit by hand).
- `errors/<engine>.yaml`: rules that turn a server error (code, message, PostgreSQL position, SQL Server line) into a
  range of the statement (README, "Server errors"); `tests/errors/` provokes each error on every target. Its `classes`
  give an error a class (connection-lost, deadlock, duplicate-key, ...; README, "Error catalogue and classes");
  `tests/error-classes/` provokes them in scenarios with several sessions. `error-lists/<engine>/<version>.yaml`
  (generated by `dbspecs error-codes` from the engine's sources / sys.messages; never edit by hand): every code with
  its symbolic name.
- `statements/<engine>.yaml`: statement classification from the first words (class = syntax spec id where one exists)
  with facts: rows, writes, transaction (transactional / implicit-commit / not-allowed / ...), changes (README,
  "Statement classification"); `tests/statements/` checks the facts on every target (marker row + ROLLBACK).
- `function-lists/<engine>/<version>.yaml` (generated by `dbspecs functions`: built-in functions with kinds, signatures
  and documentation links; never edit by hand) and `functions/<engine>.yaml` (curated additions such as descriptions).
- `object-lists/<engine>/<version>.yaml` (generated by `dbspecs objects`; never edit by hand): system
  tables, views, functions and procedures with columns and parameters (README, "System objects").
- `tests/targets.yaml` (container images; `build: tests/images/<dir>` for engines without an
  official image - the Dockerfile uses the vendor's release files and pins their checksum, and a
  fixture config can predefine tables, as for Sphinx 2.x which has no CREATE TABLE),
  `tests/cases/` (integration tests), `tests/split/` (scripts the reference splitter splits; every unit runs on the server), `tests/highlight/` (token classes
  per dialect; together they cover every entry of its lexical spec and every rule of `context/<dialect>.yaml`, the
  context rules that refine the classes), `tests/completion/` (cursor positions with the expected completion answer;
  every completed statement runs on the server), `tests/name-roles/` (generated: what the
  server misses when a name does not exist, for every name role), `tests/diagnostics/` (unfinished and wrong statements with the place
  where the grammar stops and the server's own error). Embedded engines
  (SQLite) run `tooling/dbspecs/sqlite_worker.py` inside a `python:*-slim` image (that Debian's
  libsqlite3) or locally; setup entries can be `{sql, since, until}` for version-specific DDL.
- `schemas/` JSON Schemas; `tooling/dbspecs/` Python tooling.
- `docs/design/`: design notes for proposed changes to what the bundle can express (its README has the status table);
  `docs/handover/`: why a change requested by a consumer was made, with decisions, tests, limits and what is open.

## Rules for changing specs

- **Observe before asserting.** Before writing expectations for a new query or fixture, run it
  against the real servers and look at the raw output; engines differ in surprising ways
  (quoted vs unquoted defaults, 'NULL' strings, default FK actions, ignored DESC).
- **Never weaken a test to make it pass.** A failing probe or test means the spec is wrong or
  the version range is - fix the spec, or narrow the range and document why.
- **`unknown` is not `unsupported`.** Only write `unsupported` when it is checked (probe/test)
  or documented. Mark unchecked facts with `sources: [{ evidence: unverified }]`.
- **Every query variant must return exactly the contract's columns**, in order, with the
  declared types/nullability/enums (the test runner enforces this). Add result notes to the
  variant when an engine reports something differently.
- **New version range?** Add a test target to `tests/targets.yaml` if an image exists, so the
  range boundary is exercised.
- **Older versions** (`tier: extended` targets, run with `--extended`): test a sample - every
  supported release line, the oldest version still in real use, and every known boundary - then
  narrow failures by bisecting with intermediate images. For engines with an inventory, the
  grammar diff (`inventory-diff`) gives syntax boundaries directly; bisect only for behaviour
  (wire flags, no-ops, semantics). Record what was tested: `since` = first version observed with
  the feature, a counter-example `until` the next series after the last version observed without
  it; never claim anything for versions without an image (say so in a note). Keep boundary
  versions as permanent extended targets. A test whose query has no variant for a version is
  skipped as a documented gap; to widen a range, run the oldest variant against the older server
  (all tests that exercise it must pass) and record failed attempts in `gaps`.
- **Point-release targets**: the GA and the newest release of a series (and the `X.Y` latest tags) run the full
  suite; every other point release is `role: boundary` in `tests/targets.yaml` and runs only the specs with a
  `since` / `until` between its neighbouring targets of the series, plus the generated lists (`--full` forces
  everything). How deep to bisect depends on the release model (README, "Boundary targets and staging"): bisect LTS
  series fully; short-lived / EOL series get GA + last release only, with a note that the boundary inside them is
  not pinned; no bisection for engines whose minor releases never change syntax (PostgreSQL minors, SQL Server
  CUs). Find grammar boundaries offline first (`inventory-diff` between source-tag inventories), then start
  containers only for the candidate versions.
- **Syntax examples** declare `expect: valid | invalid | semantic-error` per engine/version
  range; `validate` checks them offline for every version series, `test` against servers.
  Version annotations in EBNF (`/* @since X */`) apply to the single next item. A known deviation of a grammar
  from the server is an example with `gap: strict | loose` (README, "Known grammar gaps"), never prose alone; when a
  case cannot be described exactly, prefer accepting too much (loose) over rejecting valid SQL (strict = a bug). Operators of the dialect's lexer
  are one literal in a grammar (`'+='`, not `'+' '='`); `validate` checks it.
  Names carry a role (`label:table`, README "Name roles"); in `dml.*` and `query.*` every name needs one.
- **Operations are tested by their effect**: run the operation in a test case, then verify with
  introspection queries or an ad-hoc `sql` step. Operations that return DDL (`result_column`)
  need a `roundtrip` step (snapshot, drop, re-run the DDL, compare) - that is what proves the
  reconstruction is complete.
- **Completeness comes from the inventory, not from memory.** Before writing specs for an engine
  area, look at its inventory items; after writing them, move the matching scope rules to
  `covered`. A new engine version means: regenerate the inventory, then classify the new items.
- **Planning**: new work starts from `roadmap.yaml`; once a spec file exists, remove its roadmap
  item (`validate` complains otherwise; a syntax item that lists `engines` stays until each of them has a
  grammar in the spec, then drop the engine) and regenerate COVERAGE.md. Where an engine lacks a feature
  entirely, say so explicitly (`status: unsupported`, or `not_applicable` in query contracts) so
  the matrix shows ➖ instead of a gap.
- Test results are kept per target (`dist/verification/<target>.json`); a run with `--target`
  only replaces those targets, a run with `--only kind[:id]` (fnmatch: `syntax:dml.*`, `probe:dml.returning`,
  `test:ddl-*`, `keywords`, `inventory`, `protocol`, `connect`, `ident`) only replaces those results; the matrix uses the
  latest result of every target. Which selection to run after which change: README, "Testing" (table "What to
  run after a change"), which also names the selection for each part of `tooling/` (a full
  `test --extended -j 4 --no-cache` after changes to the runner or servers, without `--no-cache` after build or `schemas/`; syntax answers are otherwise reused from `dist/cache/syntax-results/` for 7 days, README "Syntax result cache"). Syntax results are keyed
  by example position: after adding or removing examples, rerun the whole spec on all targets.
- **Derived engines** get their own files; `extends` is lineage only, nothing is inherited.
- **A new engine on a shared wire protocol** (TiDB, SingleStore, ... on `mysql`) gets a place in
  that protocol's `detection_order` (README, "Engine detection"): no earlier engine's pattern may
  match its version text, and its pattern must match no later engine's text; `dbspecs test` proves the detection on
  every target (`ident` results), so add a target for it.
- **No vendor documentation prose** (MySQL docs are not freely licensed): facts in our own
  words, link the source.
- **Regexes** use the portable subset in README ("Regular expressions"): no `\d` / `\w`, no
  look-around, no named groups; `validate` rejects the rest. Spec regexes are compiled by other
  engines than Python's, so "works in Python" is not enough.
- **Changing what the bundle can express** (a schema in `schemas/`, the bundle layout in
  `tooling/dbspecs/build.py`) is a change to the consumer interface: add an entry to
  `BUNDLE-FORMAT.md`, and bump `FORMAT_VERSION` in `build.py` if a consumer that ignores the change
  would give a wrong answer (new enum value, new transform kind, new template syntax, changed
  meaning). New engines, versions and facts are content and need no entry.
- **Consumer requests**: a change requested by a consumer (libdbspec, QueryMole) that alters the bundle format or the
  lexer, splitter, highlighting or completion rules gets a note in `docs/handover/` before it is merged: why, decision,
  tests, known limits, what the consumer has to implement. A larger proposal starts as a design note in `docs/design/`
  (see its README). Pure data corrections need only a commit message that names the cause and the evidence.
- Keep JSON schemas hand-formatted (no re-dumping with json.dumps).
