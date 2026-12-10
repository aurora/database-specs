# database-specs

Machine-readable, versioned specifications of SQL database engines - everything a
database client needs to support an engine fully: lexical rules (highlighting, statement
splitting, quoting), wire-protocol type codes, introspection queries, capabilities with
version ranges, and SQL templates for client operations.

The repository is implementation-agnostic: no knowledge of any particular client, language
or driver. Consumers read the bundled JSON (`dist/db-specs.json`).

## Layout

| Directory | Content |
|---|---|
| `engines/` | One file per engine: versions, protocols, catalogs, version detection. |
| `protocols/` | Wire protocols: type codes and column flags as client libraries expose them (MYSQL_FIELD.type, PQftype OIDs, ...). |
| `lexical/` | Tokenizer rules per dialect: identifier/string quoting, comments, parameters, delimiters, keyword sources. |
| `capabilities/<area>/` | Yes/no/partial facts with version ranges and executable probes. |
| `operations/<area>/` | SQL a client generates itself (alter column, browse table, validate syntax) as templates per engine/version. |
| `queries/<area>/<name>/` | Query contract (`query.yaml`: parameters + normalized result columns) and one `.sql` file per engine/version variant. |
| `syntax/<area>/<statement>/` | Curated EBNF per engine (`<engine>.ebnf`) plus `syntax.yaml` with examples; rendered as railroad diagrams. |
| `keywords/<engine>/` | Generated keyword lists per exact server / library version (`dbspecs keywords`): reserved = fails as an unquoted column name, probed on the real server. |
| `tests/` | `targets.yaml` (container images; SQLite runs a small worker in `python:*-slim` images or locally) and `cases/` (integration tests). |
| `schemas/` | JSON Schemas for every file kind. |
| `tooling/` | Python tooling (`dbspecs` CLI). |

## Status

[COVERAGE.md](COVERAGE.md) shows per spec item and engine what is tested against real servers,
partly covered, only documented, not applicable or missing, followed by the planned items from
[roadmap.yaml](roadmap.yaml). It is generated (`uv run dbspecs coverage`, and after every test run).

## Conventions

- **Version ranges**: `since` is inclusive, `until` exclusive. `"8"` means `8.0.0`. Within a
  list, the last matching entry wins.
- **Status**: `supported`, `partial`, `unsupported`, `unknown`. An engine missing from a
  capability is `unknown` - never read that as unsupported.
- **Evidence** (`sources[].evidence`): `tested` (automated test here), `docs` (checked against
  official docs), `observed`, `unverified` (from knowledge, still to be checked).
- **Query contracts**: every variant returns exactly the declared columns in order. SQL uses
  `:name` placeholders; consumers map them to `?` / `$1` / their driver's style.
- **Regular expressions** (`version_pattern`, `unquoted_pattern`, lexical `pattern`, `word_pattern`):
  a portable subset that Python `re`, Rust `regex`, .NET, Java and JavaScript read alike, checked by
  `validate` (`tooling/dbspecs/patterns.py`). Allowed: literals, `.`, `^` `$`, character classes with
  ranges and negation, `(...)` and `(?:...)`, `|`, greedy and lazy quantifiers (`* + ? {n,m}`, `*?`),
  escapes of ASCII punctuation, `\t \n \r`, `\xHH` and `\uXXXX`. Not allowed: `\w \d \s \b` and
  other letter escapes (their Unicode meaning differs; write `[0-9]`, `[A-Za-z0-9_\u0080-\uFFFF]`),
  look-around, back-references, named groups (no syntax is shared by all engines), inline flags,
  atomic groups, possessive quantifiers, nested classes and `[:posix:]`. Capture groups are positional
  and only where the field defines them (`version_pattern`: 1 = major, 2 = minor, 3 = patch);
  elsewhere use `(?:...)`. `$` means end of input; inputs never end with a newline (Python's `$`
  also matches before one).
- **Templates**: mustache subset - `{{param}}` and `{{#param}}...{{/param}}` (only if set).
  Identifier parameters are quoted by the consumer using the engine's lexical spec.
- **Syntax (EBNF)**: W3C notation (pastes into https://www.bottlecaps.de/rr/ui). Version
  annotations in comments apply to the next item: `/* @since 8.0.13 */ ( '(' expression ')' )`.
  Built-ins: `identifier`, `unreserved_identifier`, `word`, `string_literal`, `text_string` (no
  N'' / X'' / charset prefix), `integer`, `number`, `expression` and `tokens` (loose: any balanced token
  run), and `token` (any single token except brackets, commas and semicolons). `A - B` (W3C exception) matches what A matches except what B matches, e.g.
  `unreserved_identifier - 'SAVEPOINT'` for a slot where the server does not take that word as a name.
  This is curated documentation-level syntax, not a parser grammar. Each example
  declares `expect: valid | invalid | semantic-error` per engine/version range and is checked
  offline against the grammar for every version series (`validate`) and against real servers
  (`test`).
- **Engine detection**: where several engines share a wire protocol (MySQL, MariaDB, Manticore,
  Sphinx), the protocol's `detection_order` lists them in the order a client tries them. For each
  engine in turn: take the result of its `identification.version_query` (each distinct query runs
  once; a failing query gives no text) or, without one, the handshake's version text; the first
  engine whose `version_pattern` matches is the server, groups 1-3 its version. `dbspecs test`
  runs exactly this on every target. A new engine on a shared protocol needs a place in that list
  where no earlier engine's pattern matches its version text, and a pattern that matches no later
  engine's text.
- **Derived engines** (MariaDB, Percona, TiDB, CockroachDB, ...) get their own engine file.
  `extends` documents the lineage but facts are never inherited silently.
- Do not copy prose from vendor documentation (MySQL docs are not freely licensed); state
  facts in your own words and link the source.

## Using the specs from a client project

- **At runtime** a client should consume the built bundle `dist/db-specs.json` (shipped as a
  resource or turned into generated code), never the YAML sources. Changes to what the bundle can
  express are listed in [BUNDLE-FORMAT.md](BUNDLE-FORMAT.md) (`format_version` is bumped for breaking ones).
- **While developing** a client, include this repository as a git submodule (pins the spec
  version the client is built against) and let people and coding agents query it with
  `dbspecs show`. Snippet for the client's `CLAUDE.md` (adjust the path):

  ````markdown
  ## Database specifications

  Engine facts (capabilities per version, introspection SQL, client operation templates,
  lexical rules, statement syntax) come from `vendor/database-specs`. Do not guess dialect
  behaviour and do not read its YAML directly - resolve it for the exact engine/version:

  ```bash
  uv run --project vendor/database-specs dbspecs show profile -e mysql -v 8.0.13
  uv run --project vendor/database-specs dbspecs show capability returning -e mariadb -v 10.6
  uv run --project vendor/database-specs dbspecs show query list-columns -e postgresql -v 16
  uv run --project vendor/database-specs dbspecs show syntax create-index -e mysql -v 8.4 --sql "..."
  uv run --project vendor/database-specs dbspecs show list
  ```

  `unknown` means not researched - not unsupported. Exit code 3 means there is no query variant
  for that version (gap). If a fact is missing or wrong, fix it in database-specs (with a test),
  not with a workaround in this repository.
  ````

## Tooling

Requires [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```bash
uv run dbspecs validate            # schemas + cross references
uv run dbspecs build               # -> dist/db-specs.json, dist/syntax/index.html (+ SVGs)
uv run dbspecs coverage            # -> COVERAGE.md, dist/coverage.html
uv run dbspecs test                # all targets in tests/targets.yaml
uv run dbspecs test --target mysql-8.4 --target postgresql
uv run dbspecs test --extended -j 4 --only syntax:dml.update   # one spec, all targets, 4 at a time
```

`show` resolves specs for one engine/version (capabilities, query variants, templates,
version-filtered grammars, a full `profile`), as text or `--json`; see `dbspecs show -h`.

`test` starts a throw-away container per target, runs every capability probe (a probe must
succeed exactly when the capability is declared supported/partial) and every test case, and
writes `dist/verification.json`, which `build` embeds into the bundle.

## License

MIT, see [LICENSE](LICENSE). This covers the specs, the bundle built from them and the tooling. Links to vendor
documentation in `sources` point to material under its own terms; none of it is copied here.
