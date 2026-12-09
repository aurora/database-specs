# Handover: portable regexes and engine detection (bundle format 2)

- Date: 2026-12-09
- Commit: `d62cb74` (Define portable regexes and engine detection (bundle format 2))
- Made from: the libdbspec session (`../libdbspec`, ADR-0001)

## Why this repository was changed

`../libdbspec` will be a Rust library with a C ABI that reads `dist/db-specs.json` at runtime. QueryMole is
its first consumer (QueryMole ADR-0054: server profiles and capabilities). The library's ADR-0001 sets one rule:
a new engine or version must be a change to database-specs only, never to the library's code. While planning
it, three problems came up. They could only be fixed here, because the library must not hold database facts
of its own:

1. **The regexes only worked in Python.** `version_pattern` used named groups (`(?<major>...)`). Python's `re`
   cannot compile that syntax (it wants `(?P<name>...)`), and .NET, Java and JavaScript spell it differently
   again. Other patterns used `\w`, `\d` and look-ahead. Those mean different things (Unicode or ASCII) in
   different engines, or do not exist at all (Rust's `regex` has no look-around). Every consumer would have
   compiled the same spec differently.
2. **Engine detection was not defined.** Each engine had a `version_pattern`, but nothing said in which
   order a client should try them. The patterns were not exclusive either: MySQL's pattern matches the
   version text of every engine on the MySQL protocol, and Sphinx's matched MySQL's. Every client had to
   invent its own order, which is engine knowledge in code.
3. **Format changes had no record.** `format_version` existed, but nothing told a consumer what changed
   between versions or when it has to change.

## What was changed

| Area | Change | Where |
|---|---|---|
| Regex subset | Defined a portable subset that Python `re`, Rust `regex`, .NET, Java and JS read alike. `validate` rejects everything else. | README "Regular expressions", `tooling/dbspecs/patterns.py`, `validate.py` |
| `version_pattern` | Positional groups 1 = major, 2 = minor, 3 = patch. A group that takes no part in the match counts as 0. | `engines/*.yaml`, `schemas/engine.schema.json` |
| PostgreSQL | Detects the version from `SHOW server_version` (`11.16`, `16.4`). Before, a guess from a different value gave `11.0.16` for 11.16. | `engines/postgresql.yaml` |
| Other patterns | No capture groups (`(?:...)`). Manticore's `word_pattern` has no look-ahead and no `\w` / `\d` any more. | `lexical/mysql.yaml`, `lexical/mariadb.yaml`, `syntax/fulltext/manticore-query/syntax.yaml` |
| Detection order | New `protocols.*.detection_order`, required where several engines share a protocol. `mysql`: manticore, mariadb, sphinx, mysql. `validate` checks that it lists exactly the engines of the protocol. | `protocols/mysql.yaml`, `schemas/protocol.schema.json`, `validate.py` |
| Sphinx | The pattern requires the `(...)` after the version, so it no longer matches MySQL. Without this, no order works. | `engines/sphinx.yaml` |
| Tests | `dbspecs test` checks each engine's own pattern against the real server (`identification`). It also runs the full detection algorithm on every target (`<protocol>.detection`, kind `ident`). | `runner.py`, `cli.py` |
| Coverage | New row "Version detection" in the Engine section. | `coverage.py` |
| Format record | New `BUNDLE-FORMAT.md` with rules for breaking and additive changes and the entries for format 1 and 2. `FORMAT_VERSION = 2`. | `BUNDLE-FORMAT.md`, `build.py` |
| Rules | CLAUDE.md: regexes use the subset; a new engine on a shared protocol needs a place in `detection_order`; changes to the bundle format need an entry. | `CLAUDE.md` |

The detection algorithm (README, "Engine detection") works like this:

1. Go through the engines in `detection_order`.
2. For each engine, take the result of its `version_query`. Run each distinct query only once; a query that
   fails gives no text. An engine without a `version_query` uses the version text from the handshake.
3. The first engine whose `version_pattern` matches is the server. Groups 1-3 are its version.

## What was verified

- `uv run dbspecs validate`: ok.
- Ran detection against all 61 targets, including extended ones (MySQL 5.6-9.7, MariaDB 10.3-12,
  Manticore 25.0-32.1, Sphinx 2.2 and 3, PostgreSQL 11-18, SQL Server 2017-2025, SQLite): 122 of 122
  checks passed. Each target was detected as the right engine with the right version.
- Checked the subset offline with Rust `regex` 1.13.1 against Python `re`: 460 checks, no differences.

## Not done / open

- **A full `uv run dbspecs test`** has not run. `dist/verification/` and `COVERAGE.md` therefore do not have
  the `ident` results yet, and the "Version detection" row shows 📄 until the next run.
- **`uv run dbspecs build`** has not run, so `dist/db-specs.json` is still format 1.
- **PostgreSQL before 10** (`9.6.24` style, three parts) is covered by the pattern but has no test target.
- **.NET, Java, JavaScript and Free Pascal's TRegExpr** were not run against the subset. Only Python and Rust
  were.
- **A licence** is still missing. It is needed before the bundle ships in a libdbspec or QueryMole release.
- **Not part of this change:** your own uncommitted work (`scope/*`, `roadmap.yaml`,
  `capabilities/dml/upsert.yaml`, `syntax/dml/insert/`) was left as it was.
