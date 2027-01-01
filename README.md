# database-specs

Machine-readable, versioned specifications of SQL database engines - everything a
database client needs to support an engine fully: lexical rules (highlighting, statement
splitting, quoting), wire-protocol type codes, introspection queries, capabilities with
version ranges, and SQL templates for client operations.

Also covered: curated statement syntax (EBNF with examples), keyword, data type, function and
error-code lists per server version, completion and context rules, server-error locations and
classes, and statement classification.

Engines so far: MySQL, MariaDB, PostgreSQL, Microsoft SQL Server, SQLite, Manticore Search and
Sphinx Search.

The repository is implementation-agnostic: no knowledge of any particular client, language
or driver. Consumers read the bundled JSON (`dist/db-specs.json`).

## Layout

| Directory | Content |
|---|---|
| `engines/` | One file per engine: versions, protocols, catalogs, version detection. |
| `protocols/` | Wire protocols: type codes and column flags as client libraries expose them (MYSQL_FIELD.type, PQftype OIDs, ...). |
| `lexical/` | Lexer and splitter rules per dialect: words, numbers, operators, quoting, comments, parameters, variables, delimiters, batches, blocks (README, "Lexing and splitting"). |
| `capabilities/<area>/` | Yes/no/partial facts with version ranges and executable probes. |
| `operations/<area>/` | SQL a client generates itself (alter column, browse table, validate syntax) as templates per engine/version. |
| `queries/<area>/<name>/` | Query contract (`query.yaml`: parameters + normalized result columns) and one `.sql` file per engine/version variant. |
| `syntax/<area>/<statement>/` | Curated EBNF per engine (`<engine>.ebnf`) plus `syntax.yaml` with examples; rendered as railroad diagrams. |
| `context/` | Context rules per dialect that refine token classes and drive completion (README, "Highlighting", "Completion"). |
| `keywords/<engine>/` | Generated keyword lists per exact server / library version (`dbspecs keywords`): reserved = fails as an unquoted column name, probed on the real server. |
| `types/`, `type-lists/<engine>/` | Curated data types per engine, and the generated spellings each server version accepts (README, "Data types"). |
| `functions/`, `function-lists/<engine>/` | Curated additions per engine, and the generated built-in functions per server version (README, "Functions"). |
| `object-lists/<engine>/` | The generated system tables, views, functions and procedures per server version (README, "System objects"). |
| `inventory/<engine>/` | Generated: everything an engine version has (keywords, grammar forms from its parser sources, built-in functions, the manual's reference index), the base for completeness (see "Inventory and scope"). |
| `scope/` | Per engine: the classification of every inventory item (covered by a spec, planned, open, out of scope). |
| `errors/` | Per engine: rules that turn a server error into a range of the statement, and rules that give it a class (README, "Server errors"). |
| `statements/` | Per engine: rules that classify a statement from its first words, with its facts (README, "Statement classification"). |
| `error-lists/<engine>/` | Generated error codes per version with their symbolic names (`dbspecs error-codes`: the engine's sources at the build commit, SQL Server's sys.messages; never edited). |
| `tests/` | `targets.yaml` (container images; SQLite runs a small worker in `python:*-slim` images or locally) and `cases/` (integration tests); corpora `split/`, `highlight/`, `completion/`, `errors/`, `error-classes/`, `statements/`. |
| `schemas/` | JSON Schemas for every file kind. |
| `tooling/` | Python tooling (`dbspecs` CLI). |
| `roadmap.yaml` | Planned specs that do not exist yet; a syntax item with `engines` stays while those engines lack a grammar in the existing spec. |
| `docs/` | Design notes (`design/`), handover notes (`handover/`) and the [tutorial for the Claude Code skills](docs/skills.md). |
| `.claude/skills/` | Claude Code skills for new versions, new engines, closing gaps and audits ([tutorial](docs/skills.md)). |

## Status

[COVERAGE.md](COVERAGE.md) shows per spec item and engine what is tested against real servers,
partly covered, only documented, not applicable or missing, followed by the planned items from
[roadmap.yaml](roadmap.yaml). It is generated (`uv run dbspecs coverage`, and after every test run).

### Inventory and scope

Completeness is measured against what an engine actually has, not against memory.
`dbspecs inventory` writes `inventory/<engine>/<version>.yaml` from the engine's own sources at the
release tag and from the running server: keywords and grammar forms of its parser, the built-in
function table, and the manual's reference index as `help:` / `docs:` items. Which sources each engine
uses is in the file's `sources` header. Items with a `group` (function, hint, plpgsql) are not SQL keywords
and stay out of the keyword lists.

`scope/<engine>.yaml` classifies every item with rules (first match wins): `covered` (with the specs that
describe it), `planned` (with a `roadmap.yaml` item), `open` (with what is unknown) or `out-of-scope`
(with a reason). `validate` fails on unclassified items and on rules that match nothing. COVERAGE.md
lists the open and planned items per version. `dbspecs inventory-diff <engine> <old> <new>` shows the
items added and removed between two versions, which gives the grammar boundaries of a new release.

### Claude Code skills

`.claude/skills/` holds skills that automate the recurring work: `/new-version` (a new release of a known
engine), `/new-engine`, `/next-gap` (one gap at a time, also in a loop) and `/audit-inventory` (an
independent completeness review). See the [tutorial](docs/skills.md).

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
  other letter escapes (their Unicode meaning differs; write `[0-9]`, `[A-Za-z0-9_]`),
  look-around, back-references, named groups (no syntax is shared by all engines), inline flags,
  atomic groups, possessive quantifiers, nested classes and `[:posix:]`. A class for "these and everything outside
  ASCII" is written as a negated one, `[^\x00-\x2F\x3A-\x40\x5B-\x5E\x60\x7B-\x7F]` for letters, digits, `_` and the
  rest: a range up to `\uFFFF` would leave out emoji in engines that work on code points (Python, Rust). Capture groups are positional
  and only where the field defines them (`version_pattern`: 1 = major, 2 = minor, 3 = patch);
  elsewhere use `(?:...)`. `$` means end of input; inputs never end with a newline (Python's `$`
  also matches before one).
- **Templates**: mustache subset - `{{param}}`, `{{#param}}...{{/param}}` (only if set) and
  `{{^param}}...{{/param}}` (only if not set). Identifier parameters are quoted by the consumer using the
  engine's lexical spec ("Queries and templates").
- **Syntax (EBNF)**: W3C notation (pastes into https://www.bottlecaps.de/rr/ui once the name roles, `:table`, are removed). Version
  annotations in comments apply to the next item: `/* @since 8.0.13 */ ( '(' expression ')' )`.
  Built-ins: `identifier`, `unreserved_identifier`, `plain_identifier` (no keyword of the engine at all, by its
  complete keyword list, or a quoted identifier: slots where the parser takes only a plain name), `word`, `label`
  (any word, keywords included, or a quoted identifier: an alias after AS, a field after a dot), `operator` (one
  operator token of the dialect's lexer: an entry of `operators`, or with `generic_operators` any run it reads as one
  token, a single character included), `string_literal`, `text_string` (no
  N'' / X'' / charset prefix), `integer`, `number`, `expression` and `tokens` (loose: any balanced token
  run), and `token` (any single token except brackets, commas and semicolons). `A - B` (W3C exception) matches what A matches except what B matches, e.g.
  `unreserved_identifier - 'SAVEPOINT'` for a slot where the server does not take that word as a name. A grammar
  may not define a rule with a built-in's name.
  A name built-in or a rule can carry a role (`label:table`): what the name stands for, see "Name roles".
  Grammars match the tokens of the dialect's lexer (`lexical/<dialect>.yaml`, `operators` / `generic_operators`): an
  operator the lexer reads as one token is written as one literal (`'+='`, `':='`, `'=>'`, `'&&'`, PostgreSQL
  `'-|-'`), never as two (`'+' '='`), and a multi-character literal must be one token of the lexer. `validate`
  reports both. A parameter is spelled out in grammars as its sign (the first
  character) and the rest as one word or number (`'$' integer`; `$::a` is `$` and the word `::a`).
  Keyword literals (`'SELECT'`) match a word ignoring case, and the built-ins `identifier` / `word` exclude the
  grammar's keywords in any case. A grammar entry with `case_sensitive_keywords: true` (embedded languages whose
  operator words count only in one spelling: FTS5 `AND`, Manticore `MAYBE`, `@@relaxed`) compares both exactly, so
  `and` there is an ordinary word.
  A grammar may use other grammars of the same engine (entry `uses: [query.expressions]`, recursively): their rules
  count as if defined in its file. A rule defined in both must be identical, unless the entry lists it in
  `overrides`; then its own definition replaces the used one everywhere, also inside the used grammar (the
  expression grammar's hooks `query` / `subquery`, which a statement grammar fills with its query expression). Two
  used grammars that both define a rule define it identically (else `validate` fails), and a used grammar's own
  overrides apply when it is merged; in a diamond where only one branch overrides a rule, the using grammar must
  override it too. The merged grammar is one grammar: its keywords (all of them, for `identifier` / `word` /
  `unreserved_identifier`) are those of every merged rule, imported rules are filtered by the same version and
  matched with the using entry's settings, which `validate` requires to equal the used entries' `lexical`,
  `word_pattern` and `case_sensitive_keywords` (a used grammar may start later,
  say at 15 instead of 11, when `/* @since 15 */` guards every way to its rules; `validate` checks it). Fragment specs such as
  `query.expressions` start at a non-statement rule; their examples run through `wrap` (`{{sql}}`: the example as
  it is, `{{literal}}`: quoted as a string literal). The offline check tokenizes a `{{sql}}` fragment inside its wrap
  and drops the wrap's tokens again, so the fragment lexes as on the server (a leading `system` is no client command).
  This is curated documentation-level syntax, not a parser grammar. Each example
  declares `expect: valid | invalid | semantic-error` per engine/version range and is checked
  offline against the grammar for every version series (`validate`) and against real servers
  (`test`). On the server, `semantic-error` needs an error outside the engine's `syntax` error class
  (`errors/<engine>.yaml`): a syntax-class error makes the statement `invalid`, whatever the error says about it.
  `invalid` itself takes any rejection (parse-time restrictions such as a missing alias are invalid SQL without
  being syntax-class errors), except for a loose gap, which needs a syntax-class error.
  With `severity: warning` (optimizer hints) the server runs the statement and reports a mismatch as a warning: the
  first warning (not a note) then takes the place of the error (`invalid` needs one of the syntax class there), and a
  client shows a grammar rejection as a warning.
- **Known grammar gaps**: where a grammar knowingly deviates from the server, the case is an example with
  `gap: strict` (the grammar rejects a statement the server parses; `expect: valid | semantic-error`) or
  `gap: loose` (the grammar accepts a syntax error; `expect: invalid`), never prose alone. `test` still checks the
  server against `expect` on every target (with the error class rule above, so the direction of a gap is checked
  too) and reports the result as `gap`; `validate` fails once the grammar agrees (remove the marker then), also at
  the grammar's own version boundaries. COVERAGE.md shows a syntax cell with gaps as ◐ with their count. For a client a strict
  gap is the worse kind (an editor would flag valid SQL), a loose one only misses an error the server reports anyway:
  where a case cannot be described exactly, a grammar accepts too much rather than too little. So strict gaps are
  bugs to fix; a loose gap is acceptable when exactness would cost more than it brings (a note says why). A client
  can lower the severity of a grammar rejection for a statement class, engine and version with strict gaps.
- **Grammar coverage**: where a grammar may report an error. Generated (`tooling/dbspecs/grammar_coverage.py`), in the
  bundle as `syntax.<id>.grammars.<engine>.coverage`: a list of `{since, until, level, loose?}` over the engine's
  described series. The last range ends after the newest tested version (the newest generated keyword list, at its
  next release: 9.7.4 → 9.7.5): nothing is claimed for later versions, which have no test target. A series without
  any tested version is `incomplete`. `level`:
  - `complete`: no loose built-in (`expression`, `tokens`, `token`) is reachable from the start rule at that version
    (both sides of `A - B` count: a loose exclusion can reject too much), there is no strict gap with `expect: valid`
    and no scope rule names the spec. (A strict gap with `expect: semantic-error` is a statement the server rejects too, only
    for another reason: MariaDB `SELECT RANK (1)` asks for a stored function of that name.) A rejection is a sure error
    (with a function of the user's own of such a name it is not: "Syntax diagnostics", "How exact it is").
  - `partial`: the rules in `loose` refer to a loose built-in themselves. A rejection is a sure error only if no way
    of matching the statement up to the failing token went through one of them; otherwise the answer is "unknown"
    ("Syntax diagnostics" describes how to tell).
  - `incomplete`: the grammar lacks forms of the statement (a scope rule with status `open`, `planned` or
    `out-of-scope` names the spec in `specs`) or has such a strict gap in that range. It may reject valid SQL: no
    rejection is a sure error.
  - All of this holds for the grammar with everything it imports (`uses`): a strict gap or a scope rule of an
    imported spec makes the importing grammar incomplete too, and its loose rules count.
  - A version outside every range (before the grammar's `since`, after the newest tested version) has level
    `unknown`: treat it as incomplete. `dbspecs show syntax <id> -e <engine> [-v <version>]` prints it; COVERAGE.md
    has a table for the newest tested series. A statement's grammar is the one of its class
    (`statements/<engine>.yaml`), so a form that classifies as a spec but is missing from its grammar belongs in a
    scope rule with that spec; `validate` checks every valid example against the grammar of its class.
- **Engine detection**: where several engines share a wire protocol (MySQL, MariaDB, Manticore,
  Sphinx), the protocol's `detection_order` lists them in the order a client tries them. For each
  engine in turn: take the result of its `identification.version_query` (each distinct query runs
  once; a failing query gives no text) or, without one, the handshake's version text; the first
  engine whose `version_pattern` matches is the server, groups 1-3 its version. `dbspecs test`
  runs exactly this on every target. A new engine on a shared protocol needs a place in that list
  where no earlier engine's pattern matches its version text, and a pattern that matches no later
  engine's text.
- **Keyword lists** (`keywords.<engine>.<version>`) exist for tested versions only. For another
  version take, in this order: the list whose version is numerically equal (`17.12` = `17.12.0`);
  else a list of the same series (its version without the last component: `8.0.46` -> `8.0`,
  `17.12` -> `17`), the one whose last component is closest to the server's next component, the
  older one on a tie; else the newest list of an older series; else there is none (status unknown).
  A word (compared in upper case) is reserved if it is in `reserved`, else nonreserved if it is in
  `nonreserved`, else not a keyword if the list is `complete`, else only known not to be reserved.
- **Derived engines** (MariaDB, Percona, TiDB, CockroachDB, ...) get their own engine file.
  `extends` documents the lineage but facts are never inherited silently.
- Do not copy prose from vendor documentation (MySQL docs are not freely licensed); state
  facts in your own words and link the source.

## Lexing and splitting

How a consumer applies `lexical/*.yaml` (`schemas/lexical.schema.json`). The reference implementation is
`tooling/dbspecs/lexer.py`, reachable as `dbspecs show tokens` / `dbspecs show split`; the grammar checks use the same
lexer, and `tests/split/` checks the splitter on real servers (`dbspecs build` also writes those cases, and the
highlight corpus, to `dist/fixtures.json` for consumers' conformance tests). Consumers compare their output with `show tokens` /
`show split --json` (offsets in UTF-8 bytes).

**Which entries apply.** Every entry with `since` / `until` / `when` applies to a server version and session: ranges as
everywhere, and a `when` condition reads the session setting as text (`@@sql_mode`, `standard_conforming_strings`,
`QUOTED_IDENTIFIER`). The value is a comma-separated list; the condition holds when one item equals `value`, ignoring
case. An unset setting is not set: `enables` entries are off, `disables` entries are on. MySQL and MariaDB report
combination modes (`ANSI`, `ORACLE`) expanded in `@@sql_mode`. Escapes can carry `when` as well (`NO_BACKSLASH_ESCAPES`).

**Tokens.** At each position, the first of these that applies makes the next token:

1. a **batch separator** line (`statements.batch_separator`): at the start of the input or after a line break, a line
   holding only the keyword (ignoring case if `case_insensitive`), with `count` optionally whitespace and a positive
   integer; the token includes the line break before the line, not the one after it.
2. the close of an open **executable comment** (its `close`).
3. **whitespace**: a run of characters with the Unicode `White_Space` property (whitespace everywhere in this
   section; Python's `str.isspace` is wider) or a match of the lexical spec's `extra_whitespace` (SQL Server: control
   characters and U+200B). With `whitespace` (every dialect but SQL Server's), only the characters that regex matches:
   a no-break space is then a character of a word, as on those servers.
4. a **delimiter command** (`statements.client_delimiter_command`): at the start of a statement (only whitespace and
   comments since the start of the input, the last terminator, command or separator) and the first thing on its line,
   the keyword followed by spaces or tabs and a run of non-whitespace characters, which becomes the terminator; the
   token ends at the end of the line.
5. the current **terminator** (`statements.terminator` until a delimiter command changes it).
6. a **comment**, the longest `open` first. `requires_trailing_whitespace`: the next character must be whitespace or a
   control character (U+0000-U+001F), or the input must end. A line comment ends before the next character of
   `line_breaks` (PostgreSQL, SQL Server: line feed or carriage return; missing: line feed). A block
   comment ends at `close`, counting nested opens if `nestable`; unterminated, it runs to the end of the input (a syntax
   error when a statement is checked against a grammar, unless `may_stay_open` is `always`, or `with-content` and a character follows `open`). An
   executable comment takes `version_digits` after `open` (the longest run of digits up to `max`, if at least `min` long: major is the
   leading digits, then two each for minor and patch); if the server is older than that version, or
   the version is in `version_excluded` (`since` inclusive, `until` exclusive), it is a plain comment up to `close`. Otherwise `open` (with the digits) is a token of its own, the content is lexed as SQL (no
   further executable comments), and `close` at the start of a token ends it.
7. a **quoted identifier or string**: first the rules with `prefix` / `prefix_pattern` (identifiers before strings),
   then the ones with `tag`, then the rest, the longest `open` first. A prefix is matched at the token start (case
   ignored with `prefix_case_insensitive`) and `open` must follow directly. A tagged quote opens with `open`, a match
   of `tag` (possibly empty) and `close`, and ends at the next occurrence of exactly that delimiter text, with no
   escapes. Otherwise the content runs to `close`: with `backslash`, a backslash takes the next character literally;
   with `double`, `close` twice is one `close`. With `continuation: newline`, literals separated only by whitespace
   containing a character of `line_breaks` are one token, with `continuation_comments` line comments between them too;
   only the first has the prefix. With `escape_clause` (PostgreSQL
   `U&"d!0061t" UESCAPE '!'`) the identifier's token goes on over its `keyword` (a whole word, the case of A-Z ignored) and a
   string by the rules of `strings` (continuation included), with any whitespace and comments between the parts. The
   string must be terminated, of one of the `string_kinds`, and its whole value must match `character`; the value is not
   checked if the string has a backslash while `backslash` applies to it (`E'\x21'`: escapes are not decoded). If any of
   this fails, the token ends at `close`. Unterminated, the literal runs to the end of the input.
8. with `escape_outside_quotes: backslash`, a backslash and the next character, as two tokens.
9. a **number, variable, parameter or word**: every pattern of `numbers`, `variables`, `parameters` and
   `identifiers.word_pattern` (on an older server the first of `identifiers.older_word_patterns` whose `until` is later
   than its version) is tried at the position; the longest match wins, on a tie in that order (a number
   before a word: `1e3` is a number, MySQL `123abc` a word). Before that, with `identifiers.digit_names_after` (MySQL,
   MariaDB: `.`): that character directly after a word token and directly before a match of `word_pattern` is a token
   of its own, and the next token is that match, also where a number matches (`t.1b`, `t.1`, `t.1e5` are names; after
   a quoted identifier or whitespace, as in `` `t`.1 `` or `t .1`, the number rules apply, as on the servers).
   With `number_stop` (PostgreSQL: `..`) a number ends before the first occurrence of that text that starts inside or
   directly after the match: `1..10` is `1`, `..`, `10`.
10. an **operator** from `operators`, the longest first; with `generic_operators` (PostgreSQL) a run of its
    `chars` is one operator: the longest run, cut where a comment opener starts, then without trailing
    `strip_trailing` characters (never below one) unless the run contains one of `keep_trailing_with`; an entry of
    `operators` wins when it is longer (`::`). A single character of `chars` is an operator token then.
11. any other character, as a token of its own.

The current terminator also ends a word, number or operator where it starts inside it (`DELIMITER $$` makes `END$$`
two tokens).

**Splitting.** Where a dialect has a batch separator, the units a client sends are the batches between separators
(`count` repeats the batch before it); the terminator does not split them. Otherwise a statement ends at a terminator
outside every block, and delimiter commands end the statement before them. A unit spans its first to its last token
that is not whitespace (comments count); units with nothing but whitespace and comments are dropped. The last unit
is *unfinished* (`complete: false` in `show split --json`) when the script ends inside an open block or inside an
unterminated string, quoted identifier or comment; a client should not send it as a finished statement (the server
rejects it). A last statement that only lacks its terminator is complete.

**Option `whole_executable_comments`** (off by default; the splitter's argument, `dbspecs show split --param
whole_executable_comments=true`, `options` of a split case). By default a terminator inside an open executable comment ends
the unit, as in the vendors' command-line clients, so `/*!50003 CREATE PROCEDURE p() BEGIN SELECT 1; SELECT 2; END */;`
becomes three units, of which the server rejects the first and the last. A graphical client can turn the option on: then no terminator between an executable
comment's opening and closing marker ends a unit, and the comment is sent whole, which the server accepts. Everything
else stays the same:

- `DELIMITER`: the option holds for the terminator in effect, whatever it is (under `DELIMITER ,` a comma inside the
  comment does not end the unit either). After the close the terminator in effect ends the unit.
- Delimiter commands and client commands are not recognised inside an executable comment, with or without the option:
  they are part of its content.
- An executable comment that is never closed runs to the end of the script: everything from the statement it is in is
  one unit with `complete: false`. By default only the last unit is, and the units before it are cut at the terminators.
- A comment whose version does not apply is a plain comment, never cut. Content that is several statements (`/*!50003
  SELECT 3; SELECT 4 */`) stays one unit, which the server rejects.

**Client commands** (`statements.client_commands`). The vendors' command-line clients (mysql, mariadb, psql, sqlcmd,
sqlite3) have commands that are not SQL. They are recognised, never sent, and not described beyond that. Outside
strings, quoted identifiers and comments, the longest form of an entry that matches starts a command if the entry's
`position` allows it there (`statement-start`: where a statement could start, and at the start of a line; `anywhere`)
and, with `word`, whitespace, `;` or the end of the line follows. It reaches to the end of the form or of the line
(`reach`) and becomes its own unit of kind `client-command`. Its `effect`: `ends-statement` completes the statement
before it (mysql `\g`), `discards-statement` drops it (mysql `\c`), `other` changes nothing for splitting. A command
of effect `other` inside a statement is not recognised (the units of a script are contiguous ranges), so it is part of
the statement and the server rejects it.

**Other grammars** (`other_grammar`). Session settings, each like a `when`, under which the server reads a grammar the syntax
specs do not describe; only "Syntax diagnostics" uses them.

**Setting changes** (`setting_changes`). A unit that changes, for the session, a setting that a `when` reads gets
`changes_setting` (the setting names) in `show split --json`. The client runs it, reads the new value with the entry's
`read` query and lexes the rest of the script with that value, continuing with the terminator in effect (a
`DELIMITER` before it); the value itself is never evaluated (`SET sql_mode = CONCAT(@@sql_mode, ',ANSI_QUOTES')`).
`dbspecs test --only split` runs the split cases this way. Words are compared ignoring case, over the unit's tokens that
are not whitespace or comments. A unit matches a form by its `kind`:

- `assignment-list`: the unit starts with `statement`; the rest is a list of assignments separated by `,` outside
  parentheses. A word of `session_scopes` or `global_scopes` before an assignment sets the scope for it and the
  following ones (the statement starts in session scope); a target `<variable_prefix><name>` is session scope,
  `<variable_prefix><scope>.<name>` has the scope of that word, both only for their own assignment; user variables
  change nothing. It matches when a target in session scope is one of `names` and is followed by one of `assign`.
- `set`: `statement`, at most one word of `scopes`, a word of `names`, then one of `assign`.
- `reset`: `statement` followed by a word of `names` and nothing else.
- `statement`: the unit starts with `statement` (DISCARD ALL resets every setting).
- `call`: anywhere in the unit, the word `function`, `(`, and as argument number `argument` a string whose value is
  one of `names`.
- `option-list`: anywhere in the unit, the words of `statement` followed by a list of words separated by `,` that
  contains one of `names` (SET ANSI_NULLS, QUOTED_IDENTIFIER ON).

**Blocks** (`statements.blocks`, without a batch separator). Words are word tokens compared ignoring case; comments,
whitespace and executable-comment markers are skipped. Scanning a statement:

- At a word, if blocks are open, the innermost block's `end` sequences are tried first (the longest that matches);
  a match closes it.
- Otherwise a block opens where one of its `begin` sequences starts (the longest over all applicable blocks), if:
  its `within` is absent or the statement starts with one of those sequences; with `at_statement_start`, a statement
  can start here; with `nested_only`, another block is open.
- A statement can start at the start of a statement, and inside a *statement block* (a block opened where a statement
  could start): after the dialect's `statements.terminator`, after the block's begin sequence, after a word of
  `statement_start_after`, and after a label (with `labels`: a word followed by `:`). A block opened elsewhere (a
  `CASE` expression) is not a statement block, so an `IF(` after its `THEN` stays a function.
- An `end` sequence with no block open is an ordinary word.

## Highlighting

A fixed list of token classes a client maps to colours, the same for every dialect (dialects add data, never
classes). `dbspecs show highlight` gives the class of every token (reference: `tooling/dbspecs/highlight.py`);
`tests/highlight/` holds a corpus per dialect (in `dist/fixtures.json` as `highlight`). A token's class, from the
token the lexer gives (README, "Lexing and splitting"), in this order:

| Token | Class |
|---|---|
| whitespace | none (not classified) |
| string, quoted identifier or comment left open at the end | `unterminated` |
| line comment / block comment / hint comment | `comment.line` / `comment.block` / `comment.hint` |
| executable comment: its opening (`/*!50001`, `/*M!`) and closing marker, or the whole comment where its version does not apply | `comment.executable` (the content in between is SQL and classed as such) |
| string of any kind (prefixed, dollar-quoted, hex, bit) | `string` |
| quoted identifier | `identifier.quoted` |
| number | `number` |
| parameter / variable | `parameter` / `variable` |
| client command, `DELIMITER` command, batch separator (`GO 2`; the range without the whitespace around it) | `client-command` |
| statement terminator (also a `DELIMITER` terminator such as `$$`) | `punctuation` |
| word in the reserved list of the keyword list for the version (README, "Keyword lists") | `keyword.reserved` |
| word in its non-reserved list | `keyword.nonreserved` |
| any other word | `identifier` |
| operator of the dialect (`operators`, `generic_operators`) | `operator` |
| any other single character: `( ) , . ; [ ] { }` | `punctuation` |
| one of `+ - * / % = < > ! ~ ^ & \| # ? @ :` | `operator` |
| anything else | `unknown` |

Words are compared with the keyword lists ignoring case. Where the list for a version is incomplete (reserved words
only: SQL Server, Sphinx 3), non-reserved keywords are `identifier`. `type` and `function` are in the list for the
catalogues of data types ("Data types") and functions ("Functions"), applied by the context rules
below; many type names are keywords or common column names (MySQL `SET`, PostgreSQL `name`), so a type name alone does
not make a word `type`. Without the context rules no token gets these classes, and a client that applies them refines `keyword.*` and `identifier` only (and `variable`, by the `hosts` rule).

**Context rules** (`context/<dialect>.yaml`, `schemas/context.schema.json`, reference `tooling/dbspecs/context.py`).
They refine the classes above where the position decides, over the tokens of each statement (split at terminators,
batch separators and client commands; comments skipped). A sequence is a list of words (ignoring case), literal tokens
(`::`, `(`), `$name` (a name, qualified with the `qualifier`) and `$variable`; every `$name` in a matched sequence
becomes `identifier`. An `in` condition holds where one of its sequences occurs earlier in the same statement (T-SQL
batches need no `;`). Applied in this order, a token decided by an earlier step keeps its class:

1. Type positions: after a `type_after` sequence (PostgreSQL `::`, `ALTER COLUMN $name TYPE`, a T-SQL `$variable`);
   inside a call of a `types_in_calls` function after its `after` sequence at the call's level (`CAST(x AS type)`) or
   at argument number `argument` (T-SQL `CONVERT(type, x)`); in a column definition: each item of the parenthesised
   list after a `column_lists` sequence and the table name, each item of the list after
   a `parameter_lists` sequence and an optional name whose class this step leaves alone (`PROCEDURE p (IN a INT)`,
   `JSON_TABLE(... COLUMNS (a INT PATH '$'))`), and the text after a `definition_after` sequence, is (after
   a `name_skip` sequence) a name followed by a type, unless its first word is in `not_columns`. At a type position the
   longest spelling of the version's type list (README, "Data types": the generated list resolved like the keyword
   lists; in CAST and after `::` the spellings with `cast: true`, elsewhere those with `column: true`; engines without
   CAST use the column spellings) becomes `type`, also a reserved word (`INT`). A parenthesised group may follow any
   word of a multi-word spelling (`timestamp(3) with time zone`). Spellings that are quoted identifiers (`"char"`)
   never match. Anything else keeps its class.
2. Names: after a `names_after` sequence (unless it follows a word of its `unless_after`, as in `ON UPDATE`) and a
   `name_skip` sequence (`IF NOT EXISTS`), the name is `identifier`, unless its first word is in `not_names` (`AS
   IDENTITY`). With `calls`, a name directly followed by the call parenthesis is left to step 4 (`FROM
   generate_series(1, 3)`, `EXTRACT(YEAR FROM now())`); otherwise it stays a name (`INSERT INTO t(a)`). With
   `name_lists`, a parenthesised list of plain names right after the name (`INSERT INTO t (a, b)`) is `identifier` too.
3. A name next to the `qualifier` (`t.col`) is `identifier`; with `qualifier_reserved` also a reserved word after it
   (`t.select`, MySQL and PostgreSQL). A word after it directly followed by the call parenthesis is left to step 4
   (`schema.f(1)`). With `hosts`, a variable (`@name`, not `@@name`) directly after a word that is not reserved, a
   quoted identifier or a string, without space, is the host of an account name (`user@localhost`): both are `identifier`
   (a quoted name or string before it keeps its class); not
   after the first word of a statement (`DO@a := 1`). After a space (`user @localhost`, also valid) it stays `variable`.
4. A word directly followed by the `call` punctuation, without space (`count(`), is `function`, also a reserved word
   that the version's function list has (README, "Functions": `left(`, MySQL `INSERT(`); but a type spelling after a
   name or variable is the type of a parameter or variable (`a numeric(10,2)`, `@v varchar(10)`): `type`; and no word
   is a call right after an operand (a name, number, string, type or `)`: `t VALUES(1)`, `id IN(1)`, `INT
   IDENTITY(1, 1)`, `) FILTER(`), when THEN or DO follows its parenthesis (`IF(a > 1) THEN`), or in a statement that
   starts with a `no_calls_in` sequence (`GRANT INSERT(a)`).
5. With `operand_names`, a `keyword.nonreserved` word that no earlier step decided is `identifier` where only an operand
   fits (`SELECT id, name FROM t WHERE value > 1`): the statement starts with one of its `in` sequences, the token
   before the word is in `before`, the token after it in `after`, no sequence of `unless_after` ends directly before the
   word (`EXTRACT(YEAR FROM`), and the word is not in `not` (`NULL ON ERROR`). Entries are words, literal tokens,
   `$operator` (any token of class `operator`) and `$end` (no token follows in the statement); a word that is itself a
   name matches none. Known limits: an alias without AS (`SELECT name n`: both neighbours must match, so `name` stays a
   keyword), a statement that starts with another word (`EXPLAIN SELECT`, `CREATE VIEW ... AS SELECT`), and columns
   called like a word in `not`.

Rules change only `keyword.nonreserved` and `identifier` (and a `variable` by the `hosts` rule, reserved words to `type` at a type position, to
`identifier` after a `qualifier_reserved` qualifier, to `function` when the function list has them). `validate` checks that every rule changes a class somewhere in
the dialect's corpus, or keeps a name from becoming a function (where the keyword list has reserved words only, that
is all a names rule can do), and that every word that makes a rule apply occurs in a grammar of the dialect's engines
(function names such as CAST belong to the function catalogue; the words of `operand_names` `before` / `after` may
come from the keyword lists instead; `not_names`, `not` and `unless_after` are not checked). The
corpus has a negatives case per dialect for positions where a rule must not apply. The rules are approximations: a
position no rule covers keeps the lexical class (`SET col = ...`, the second table of `FROM a, b`).

**The corpus** (`schemas/highlight.schema.json`): a script, its engines and version range, session settings, and the
`[text, class]` of every token but whitespace; `by_version` gives the class where it depends on the engine or version
(the last matching entry wins). `validate` compares the classes at every version that has a keyword list in the range,
and fails when an entry of a dialect's lexical spec (a string, quote, comment, number, parameter or variable kind, an
operator, a client command, the delimiter command, the batch separator) is the source of no token in that dialect's
corpus. `dbspecs test --only highlight` also runs each script on the targets, split into units as a client sends them
(`run: prepare` prepares the units with placeholders instead, `run: reject` expects every unit to fail, `run: none`
does not send the script).

## Completion

Completion at a cursor, level 1 (libdbspec ADR-0004): `dbspecs show complete -e <engine> -v <version> --sql 'SELECT
o.| FROM orders o'` (the cursor written as `|`; another marker with `--param cursor=<text>`, for statements that
contain `|` themselves; reference `tooling/dbspecs/completion.py`). The answer:

- `slots`: what fits at the cursor, from a fixed list: `keyword`, `function`, `type`, `schema`, `table`, `column`,
  `relation` (a table reference: schema or table), `procedure` (the name of a procedure), `argument` (the name of a parameter
  in an EXEC call: `@name =`), `time-zone` and `use-hint` (a name inside a string), `new-name`, `new-alias`, `unknown`. The client fills them from its
  schema cache, the function catalogue ("Functions") and the data types ("Data types"). An empty list means nothing
  to complete: the cursor is inside a string (but see `strings` below), a comment, a number or a variable (also right after `@` / `@@` where
  the dialect starts a variable with them). `unknown` means the rules do not know the position.
- `qualifier`: the name before a `.` at the cursor and the relation in scope it names (columns of that relation);
  aliases are looked up first, then table names without alias. In a relation position (`FROM sales.|`) the qualifier
  is a schema and the relation is null: tables of that schema. Before the name of a procedure (`EXEC sys.|`)
  it is the schema too, with the `database` when written (`EXEC master.dbo.|`); an empty text for `EXEC master..|`.
- `relations`: the relations in scope (`name`, `alias`, `kind` table / cte / derived / function, and `columns` where
  the statement names them: a CTE's column list or select list, a derived table's select list with plain names and
  aliases, `AS x (a, b)` after a derived table or table function).
- `ctes`: the CTEs of the statement (`name`, `columns` where known), candidates for a relation position.
- `replace`: the range (and text) a choice replaces: the word or quoted name the cursor is in or at the end of. In
  `--json` the offsets are UTF-8 bytes of the whole input without the cursor marker, as in the other show kinds.
- `signature`: the innermost call around the cursor (`function`, `argument` counted from 0, the `signatures` of the
  function list) and the enclosing calls (`outer`), or null. Where the function has forms ("Functions", "Forms"),
  `params` lists the parameters that may begin or go on at the cursor (`name`, `slot`, `values` of a keyword
  parameter), and the slots follow them: a `type` parameter gives `type`, a `keyword` parameter `keyword` (the client
  offers its values), keywords of the form that may come next add `keyword`, a parameter that goes on keeps the
  expression rules. `argument` is null after a keyword that separates
  arguments (`CAST(x AS |`, `TRIM(LEADING 'x' FROM |`, `EXTRACT(YEAR FROM |`): the position is no plain argument.
- `signature` of a procedure (`CALL p(1, |`, `EXEC p 1, |`; also in `outer`) has `kind: procedure`, and `schema` and `database`
  when written. The name may be quoted and stand apart from the parenthesis. `signatures` is there when it is a system
  procedure of the object list with known parameters, never those of a function of the same name; the client has the ones of
  its own procedures. A name is a system procedure when schema and name match (ignoring case); on SQL Server `sp_...` and
  `xp_...` also without a schema and with `dbo`. In EXEC the parameter in `@name = |` is in `argument_name`; `argument` is
  null from the first named argument on. A procedure whose name is in a variable (`EXEC @p 1, |`) has no signature.

The rules are the `completion` section of `context/<dialect>.yaml`:

- `clauses`: sequences that open a clause (`open`, words, `$name` for any name, `$number`), with the slot of its items
  (`relation`, `expression` = column / function / keyword, `column`, `new-name`, `procedure`); `arguments` when the arguments of
  a procedure follow its name without parentheses (EXEC); `list` when a comma starts the next
  item (of procedures: DROP PROCEDURE a, b); `alias: false` when a relation clause takes no alias (INSERT INTO, TRUNCATE); `unless_after` (words or punctuation
  directly before the opener that rule it out: `CHARACTER SET`, `GRANT EXECUTE`), `only_after` (the opener counts only at the
  start of the unit or directly after one of these: where a statement begins, since `call` can be a column) and `in` (statement starts the opener applies in: INTO only in INSERT).
- `strings`: literals that hold a name (`after`, the tokens before the literal; `slot`; `list` when more follow after commas). The
  answer is that slot, and `replace` is the content between the quotes as written; when the literal is not closed or contains a
  line break (it then ends at a quote of the code after it) only what stands before the cursor. Comments between the tokens do
  not count. Only literals in single quotes, plain or with the prefix `N`, `E` or `U&`; nothing in the prefix.
- `alias` (the alias keyword), `not_alias` (words after a table reference that are no alias), `skip` (words after an
  opener that are no item: DISTINCT, TOP n), `stop` (words that end a clause into a position the rules do not describe:
  LIMIT, OFFSET, FOR UPDATE, `INTO` of SELECT ... INTO), `set_operators` (UNION / EXCEPT / INTERSECT and dialect
  variants) and `lateral` (the word that lets a derived table see the tables before it: LATERAL, T-SQL APPLY).

The reference works over the tokens of the unit around the cursor (the statement or batch the splitter gives; text
after a terminator is the next statement), per parenthesis level:

1. Inside a string, comment, number or variable, or in the escape clause after a quoted name: no slots, with two exceptions: a
   string of `strings`, and a variable typed where an argument of EXEC begins (`argument`; `relations` and `ctes` stay empty).
   The name of a quoted identifier is its content with doubled quotes resolved, without prefix and escape clause; Unicode escapes
   (`U&"d\0061t"`) are not decoded. After a terminator or at the start: `keyword`, without relations.
2. In a `procedure` clause (below): its answer. The clause is chosen as in step 6.
3. A `.` before the cursor: see `qualifier`; unknown qualifier: `table`, `column`, `function`.
4. A type position of the context rules ("Highlighting", "Context rules": a type spelling placed at the cursor would be
   `type`): `type`.
5. Inside parentheses: a routine's parameter list (new name, then type); a column list after a relation name
   (`INSERT INTO t (|`, `CREATE INDEX i ON t (|`, `REFERENCES t (|`): `column`; a call's arguments: an expression
   (clause openers inside a call such as the FROM of TRIM do not count); plain parentheses continue the expression
   clause around them.
6. Otherwise the last clause opener at the cursor's level before it (the opener that ends last, the longest of those
   ending at the same token) decides: in a `relation` clause a relation (at the start or after a comma of a list), a
   new alias after the alias keyword, `new-alias` or `keyword` after a table reference, `keyword` after its alias,
   `unknown` after a `not_alias` word; in an `expression` clause an expression at the start, after a comma, `(`, an
   operator or a keyword, a new alias after the alias keyword, else `keyword`; in a `new-name` clause `new-name` right
   after the opener. A `stop` word between the opener and the cursor, or no opener: `unknown`.

**The procedure clause** has an end, which matters in T-SQL, where the unit is a batch of many statements. From its opener
(after `skip` words) the tokens at its level are read as

- without `arguments`: `name [(...)]`, with `list` more of them after commas;
- with `arguments`: `[@status =] name[;number] [[@parameter =] value [OUTPUT | OUT]] {, ...}`. The name can be a variable; a
  value is a variable, a string, a number (with a sign), a quoted name, or a word that is not reserved, `DEFAULT` or `NULL`.

The first token that does not fit ends the clause (`EXECUTE AS`, `EXEC (...)`, a `;` without a number, WITH, the next statement).
Up to there no other opener counts (`OUTPUT` after an argument). When it ended before the cursor and nothing opened since, there
is no clause: the other steps answer, else `unknown`. When the cursor is still in it:

| Cursor | Slots |
|---|---|
| where a name goes: at the start, after a `.`, after a comma with `list` | `procedure` |
| where an argument begins | `argument`, `keyword` (DEFAULT, NULL); after a named argument only `argument` |
| on a word with `@` there | `argument`; it can be a variable as well, and `replace` includes the `@` |
| after the name (without `arguments`), after `@parameter =`, after a value | `keyword` |

Relations in scope: those of the cursor's branch of a set operation (`SELECT ... UNION SELECT |` sees only its own
FROM) and of the enclosing levels (a correlated subquery sees the outer tables), but a derived table in FROM does not
see the query around it unless it follows `lateral`. The derived table the cursor is in is not its own relation. An
INSERT target is not in scope in the SELECT that fills it; in T-SQL `UPDATE x SET ... FROM t x` the target `x` is the
alias of `t`. A CTE (`WITH [RECURSIVE] name [(columns)] AS [[NOT] MATERIALIZED] (...)`) is known everywhere in the
statement. `USING` columns and the special cases of each dialect answer `unknown` or nothing at level 1.

### From the grammar

Level 2: what the grammars take at the cursor, as `grammar` in the answer of `dbspecs show complete` (reference `grammar_at`,
`expected_after` in `tooling/dbspecs/diagnostics.py`):

- `expected`: words, signs and names with their roles, in the notation and order of "Syntax diagnostics"; `end` where the statement can
  end. It is also there after a complete statement (`SELECT a FROM t |`: `WHERE`, `JOIN`, `new-alias`, ...).
- `syntax`: the specs whose grammars took the text before the cursor.
- `loose`: the answer is not sure, other tokens can fit too (the cases are named below).

It adds to the answer above and replaces nothing in it: the grammar knows the position (index, partition, window, collation, the words that
can follow), the rules know the relations in scope. Which one a client uses for the names:

1. `signature.params` where a parameter is a `keyword` or `type`: its `values` (`DATEADD(|`).
2. The names of the grammar, where there is an answer that is not `loose`. Names and words of `expected` are kinds, not a promise: after every FROM of
   SQL Server `alias` and `column` are among them, for `x.nodes(...)` in a correlated subquery.
3. The `slots`.

`grammar` is null

- inside strings, comments and numbers, at the end of a line comment, and in and directly after a variable or parameter (`EXEC p @x|`). At the end
  of a number or of a closed `/* */` there is an answer;
- where no grammar takes the text before the cursor;
- where a grammar takes it only with a reserved word at its end as the qualifier of a name, so that nothing but `'.'` is expected (`SELECT a, FROM |`,
  the rule of "Syntax diagnostics"). This counts per grammar.

**How it is found.** The text is that of the unit before the cursor, or before the word being typed (`replace`). It is divided into tokens, and the last
statement of it counts.

1. Nothing before the cursor: the starts of all statements. These are what the grammars of whole statements expect at the beginning, and the first words
   of all `match` lists of the "Statement classification" (also of statements without a grammar: `USE`).
2. The statement and its class come from "Statement classification", with the `;` after it, if there is one. In a T-SQL batch one ended by `;` is left
   behind when a word follows.
3. Asked are the grammars of the class and of the classes the text could still become: those with a rule of which the words from the main statement to the
   end are only the beginning (gaps included; here the last word is complete, unlike in step 5 of "The statements of a unit").
   `expected` is the union of what the grammars that take the text tried after the last token.
4. T-SQL, when none of them takes it: the statement ends where step 4 of "The statements of a unit" ends it, and the next one is looked at from there. A
   statement whose class has no grammar (`DECLARE @x int`) ends at the first word outside parentheses that starts a statement, unless some grammar takes the
   whole text. That end is a guess: `loose`.
5. Else all grammars of statements are asked. When none takes the text and it ends in `;` (`SELECT 1;|` in a T-SQL batch): step 1. The `;` is tried
   first because it can belong to the statement (the body of a routine).
6. T-SQL: where `end` is expected, the next statement can begin, so the first words of step 1 that are reserved are added (`SELECT a FROM t SEL|`), except
   `WITH`, which needs a `;` before it. The others would be read as an alias, or need the `;` too (`THROW`). Not for a statement that takes the rest of
   the batch (`rest_of_batch`).

`loose` is true when a loose built-in took part in one of the ways, when an end was guessed (step 4), when the class has no grammar, and when the coverage of
the class's grammar is neither `complete` nor `partial`. If that grammar did not take the text, the coverage of all that did counts.

The answer is for the default settings. In a session with `other_grammar` (MariaDB `sql_mode=ORACLE`) treat it as `loose`.

Long input: the time grows with the length of the last statement. A client that asks at every key can keep the end of the statement before it, which
does not change while the text before the cursor only grows after it, and need not ask inside a word: the answer is that of its start.

**The corpus** (`tests/completion/*.yaml`, `schemas/completion.schema.json`): per dialect statements with a cursor and
the expected answer in a compact form (`slots`, `qualifier`, `qualifier_relation`, `relations` as `name AS alias
[cte] (columns)`, `ctes`, `replace`, `signature` as `function#argument:param|param in outer#argument`, `?` for a null argument, a
procedure as `procedure schema.name#1` or `#@name`; `parameters`: the names in the `signatures` of a procedure;
`names`: the roles of the names in `grammar.expected`, sorted, a name without a role by its built-in, null without an answer; `words`, `not_words`: words
and signs that are or are not in it); only the fields given are compared. `cursor` names another marker than `|`. `validate` compares them at every version
with a keyword list and fails when an opener of a dialect's `clauses` or a rule of its `strings` decides no case. `dbspecs test --only completion`
also runs each case's `complete` text at the cursor on the targets (a completed statement the server rejects means a
wrong slot or relation) and each `reject` text, which must fail there (a column of another branch or of the outer
query, which the answer leaves out). The cases are in `dist/fixtures.json` as `completion`.

## Name roles

In a grammar a name can say what it stands for: `label:schema '.' label:table`. The built-in (`identifier`, `unreserved_identifier`,
`plain_identifier`, `word`, `label`) decides which words are a name there, the role what kind of name it is. A role never
changes what matches; it is reported with the built-in where a name is expected ("Syntax diagnostics", "From the grammar").

| Role | The name is |
|---|---|
| `database`, `schema`, `table` | that object; `table` also a view, a CTE, or the search index of Sphinx and Manticore |
| `alias` | a table of this statement: its alias, or its name when it has none |
| `column`, `field` | a column (also an alias of the select list where the server takes one); a part of a value: composite field, JSON key, method or property |
| `function`, `procedure`, `parameter`, `type`, `sequence` | that object; `parameter` in `name => value`, `@name = value` |
| `index`, `partition`, `constraint`, `collation`, `charset`, `cursor`, `window` | that object |
| `variable` | a user, system or local variable, without its sign |
| `query-block` | the name of a query block in an optimizer hint |
| `object` | another named object (linked server, filegroup, operator class, period, package, ...) |
| `option` | a word of a set the server knows: an option, a format, a unit |
| `new-alias`, `new-column`, `new-cte`, `new-window`, `new-name` | a name given here: to a table of the statement, to a column of a result or relation, to a CTE, to a window, to anything else. Nothing to offer, but a name to remember |

- A role on a rule (`name:table`, `column_list:new-column`) goes to every name in the rule that has no role of its own, through the
  rules it refers to, each only for this reference. Read it as a copy of the rule per role. Names in B of `A - B` have none.
- Where a name can be several things there is an alternative for each: `SELECT |` expects `column`, `alias`, `schema`, `function`.
  A role says what the grammar allows, not what exists: that is the client's schema.
- Every name in the grammars of `dml.*` and `query.*` has a role (`validate` checks it). In the other areas a name can be without one:
  its kind is then unknown.

**Checked on servers** (`tests/name-roles/<engine>.yaml`, `schemas/name-roles-test.schema.json`): `dbspecs name-roles` takes names in the examples until every place
in the grammars that gives a role, and that an example reaches, has a case, replaces each name by one that does not exist, and keeps which role the server's message confirms
("Unknown column", "Table ... doesn't exist"). `runs`: a new name, any will do. Without `server` the message does not say it, and the role is only recorded.
Messages that contradict the role are printed, not stored: read them. `validate` compares the roles, `test` the messages on the target the file names.
Regenerate the file after a change of roles or of the examples in it; review the difference. Optimizer hints are not in it (a server ignores a wrong name there).

## Data types

The built-in data types per engine and version, for completion (after a column name in CREATE TABLE, after `AS` in
CAST) and, with context rules, highlighting. Two parts (`schemas/types.schema.json`, `schemas/typelist.schema.json`):

- `types/<engine>.yaml` (curated): one entry per type with its other spellings (`aliases`: the server reports the same
  base type for all; defaults such as the length of a bare spelling may differ, see the notes), `category` (a fixed
  list: integer, decimal, float, string, binary, bit, boolean, date-time, json, xml, spatial, network, uuid, range,
  text-search, vector, enum, other), `params` (in parentheses after the name, or in brackets with `brackets`; after
  the first `params_after_word` words of the name where the name has words after them, PostgreSQL
  `time(3) with time zone`; `required` ones must be given), `docs`, and optionally a one-sentence `description` in our
  own words and `internal` (catalogue types not documented for users). Column shorthands that are no types (MySQL
  `SERIAL`, PostgreSQL `serial`) are listed too, as completion candidates; their description says so.
- `type-lists/<engine>/<version>.yaml` (generated by `dbspecs types` from the test targets, never edited): every
  spelling the server accepts, probed as a column type (`CREATE TEMPORARY TABLE`) and in `CAST(NULL AS ...)`, with the
  type the server reports for such a column (`SHOW COLUMNS`, `format_type`, `TYPE_NAME`, `DESC`, without the
  arguments the probe passed; SQLite: the affinity the name gives, and whether a STRICT table takes it). The CAST probe
  only shows that parser and catalogue take the name (PostgreSQL also casts NULL to some pseudo-types). PostgreSQL and
  SQL Server also list every built-in type of their catalogue (`complete: true`); for the others only the curated
  spellings are probed, in the default session settings (MariaDB's Oracle-mode types are in the notes).

`validate` keeps both in step: every listed spelling belongs to an entry, every entry spelling is accepted by some
tested version, and the spellings of one entry report the same type. `dbspecs test --only types` regenerates the list
on each target and compares. The bundle's `types` section merges them: per engine `complete`, the tested `versions`,
and per type its spellings, each with the version ranges it works in as a column type (`column`), in CAST (`cast`,
engines with CAST) and in a STRICT table (`strict`, SQLite), and the `reported` type with the ranges of each value.
A range boundary between two series is the later series (`8.0`), one inside a series the first tested version with
the new state (`8.0.17`); an empty list means never on a tested version. Versions older than the first of `versions`
are unknown, not unsupported. `dbspecs show types -e <engine> -v <version>` resolves a version like the keyword lists.

## Functions

The built-in functions per engine and version, for highlighting (a call of a reserved word such as PostgreSQL
`left(`), completion and signature help (with the argument syntax of calls with their own grammar, "Forms", and a
one-sentence description of every documented function). Two parts (`schemas/functionlist.schema.json`,
`schemas/functions.schema.json`):

- `function-lists/<engine>/<version>.yaml` (generated by `dbspecs functions` from the test targets, never edited):
  every function with `kinds` (scalar, aggregate, window, table, procedure; an aggregate usable with OVER lists both),
  `signatures` (`params` with types, or the argument count: `arity` exactly, `min_arity` at least), `docs` and
  `internal` (exists, but not documented for users: completion hides it, highlighting knows it).
  - PostgreSQL: every function of `pg_catalog` (`pg_proc`, `complete: true`) with its signatures (parameter names and
    types, `optional` for those with a default, `variadic`, `within_group` for the arguments of an ordered-set
    aggregate's WITHIN GROUP (ORDER BY ...), the return type; `SETOF` results are `table` functions). Documentation
    links from the book index (ignoring case) and the names the function pages mark as functions, of the same major
    version; a function in neither is `internal` (operator implementations, type I/O, support functions).
  - SQLite: `pragma_function_list` on a fresh connection (the built-in functions and those of the compiled-in
    extensions, which depend on the build, not only on the version), its `narg` as signature (-1: `min_arity` 0, -n:
    `min_arity` n - 2), the pure window functions as `window`, plus the eponymous table-valued JSON functions. 3.27
    has no pragma: the inventories' names, probed. Links to the page of the function's family, with an anchor only
    where the page has one.
  - The other engines have no catalogue of built-ins and are probed: every candidate (from the inventories of all
    versions and the documentation: MySQL / MariaDB `item_create.cc`, the grammar's function productions and the
    server's help topics with a function page and the function topics of every inventoried version's help tables,
    whose URLs differ between versions; SQL Server the reference's function pages; Manticore its function table
    `g_dFuncs`, its Functions pages and the aggregate words of the grammar; Sphinx those plus the names its manual
    writes as NAME()) is called with 0 to 12 arguments (NULL, or a literal where NULL is a syntax error: `NTILE(1)`,
    `LAG(x, 1)`; Manticore / Sphinx literals only). The error tells a wrong count, a missing function, a call that needs
    OVER (counted again with it), a call that is only valid with its own syntax, or (MySQL 3566) a function users may
    not call (`internal`); any other error is a call the server understood. `min_arity` when 11 and 12 arguments work.
    Names that parse only with their own syntax (CAST, EXTRACT, JSON_TABLE, SQL Server TRY_PARSE, CURRENT_TIMESTAMP,
    OPENROWSET, Manticore ANY(... FOR ... IN ...)) are listed only when a real call of that syntax works, without
    signature. `aggregate`: a call over two rows gives one row (also with NULL values); `window`: OVER () is accepted
    for a call with arguments. Functions with side effects (SLEEP, GET_LOCK, LOAD_FILE ...) get NULL arguments only.
    `JSON_ARRAY_INTERSECT(NULL, NULL)` crashes MariaDB 11.5 - 11.7 and is probed with `'[1]'`; a lost connection
    stops the generation. Documentation links: MySQL / MariaDB the help tables (a NAME FUNCTION topic first; the MySQL
    9.x images' help tables point at the 9.1 manual), else the nearest inventory's; SQL Server the function pages;
    Manticore its Functions pages; Sphinx 3 its one-page manual.
  - Documentation pages are cached in `dist/cache/docs/` (generation and `test` do not depend on the live sites once
    fetched).
- `functions/<engine>.yaml` (curated, optional): per function a `description` in our own words, a better `docs` link,
  `notes`, `forms`. Every name must occur in a generated list, except a `construct`: grammar that looks like a call
  but is no function the server lists (PostgreSQL `CAST`, `COALESCE`, `CURRENT_DATE`, the XML and SQL/JSON
  constructors; SQLite `CAST`, `RAISE`; SQL Server `COALESCE`, `NULLIF`, `USER`), kept here with its `kinds`, `docs`,
  `forms` and a `since` / `until` range.

**Forms** (`dbspecs.forms`): the argument syntax of a call with its own grammar, for signature help and completion
inside the call. A form is text such as `TRIM([{BOTH|LEADING|TRAILING}] [<remstr>] FROM <str>)`: `WORDS` are keywords,
`<name>` or `<name:slot>` a parameter (slots: `expression`, the default; `type`; `keyword`, one word of the form's
`values`; `name`, a new name; `list`, expressions with commas such as ORDER BY a, b; `unknown`, text the rules do not
describe: character set names, Manticore's `{option=value}` lists), `[...]` optional, `{a|b}` a choice, `(...)` a
parenthesised group, `item...` one or more (after an optional item: zero or more), punctuation `,` `:` `*` `=`. The
whole form is `NAME(...)`, `NAME` (no parentheses: `CURRENT_DATE`) or `NAME[(...)]` (optional). A form may have its own
`since` / `until` within the function's range, an `example` (one statement or a list run in order) that
`dbspecs test --only functions:<engine>.forms` runs on every target in range (after a failure the rest still runs, so
cleanup statements are not skipped), and `probes`: per keyword parameter a statement with `{}` that the test runs once
for every value. `validate` checks that every call of the function in the example fits the form (the matcher reaches
its closing parenthesis). The bundle carries the parsed form
(`parens`, `parts`: `{keyword}`, `{punct}`, `{param, slot, values?}`, `{optional: [...]}`, `{choice: [[...], ...]}`,
`{group: [...]}`, `{repeat: part}`), not the example. Matching (the reference: `forms.candidates`): the call's
arguments before the cursor, one unit per token at the call's level and one per parenthesised group, are matched
against the parts; a parameter takes one or more units: an expression up to any keyword of the form, a `list` or
`unknown` parameter up to a keyword that may follow it in the form (`PASSING 1 AS x`), each also up to the keywords of
the function's other forms (NULL, TRUE, FALSE, UNKNOWN and NOT are values, not ends), and no comma except `list` and
`unknown`; a `keyword` parameter takes one word. Words of a qualified name (`t.value`) are no keywords. What may follow is
the answer: parameters that may begin or go on at the cursor, keywords and punctuation that may come next. Forms
cover CAST / CONVERT / TRY_* / PARSE, EXTRACT and the interval units of DATE_ADD and its relatives, TRIM ... FROM,
SUBSTRING ... FROM ... FOR, POSITION ... IN, OVERLAY, GROUP_CONCAT ... SEPARATOR, the SQL/JSON and XML constructors
and queries, the date parts of SQL Server's DATEADD family, the niladic date / user functions, and Manticore's
ANY / ALL / INDEXOF (... FOR x IN ...) and the option lists of its grouping functions, MySQL / MariaDB MATCH ... AGAINST
(two constructs), MariaDB's dynamic-column and sequence functions and SQL Server's IDENTITY(type, ...). Not forms: the
aggregate modifiers PostgreSQL and SQL Server allow on every aggregate (DISTINCT, ORDER BY inside the call, WITHIN GROUP
and FILTER after it); MySQL / MariaDB allow ORDER BY inside a call only for GROUP_CONCAT (and MariaDB JSON_ARRAYAGG),
which have forms. Option names inside Manticore's option maps are roadmap `lexical.function-options`.

`dbspecs test --only functions` regenerates the list on each target and compares. `validate` checks names and
signatures and that every inventory function item the scope covers by `functions:<engine>` is in some list. The
bundle's `functions` section merges the lists per engine: `complete`, the tested `versions`, and per function the
kinds, docs and `internal` of the newest version that has it, the version ranges it exists in (`versions`), its
signatures with their own `versions` where they differ from the function's (internal functions carry none), and the
curated fields. Ranges follow the rule of "Data types". `dbspecs show functions -e <engine> -v <version> [NAME]`.
Constructs that are grammar, not functions, are curated (`construct`, above); `CASE` is no call and stays out. In the
bundle a construct has `construct: true` and `versions` from its `since` / `until`; a function with forms has `forms`.
System procedures and schema-qualified system functions (SQL Server `sp_*`,
`sys.fn_*`, the `sys` schema of MySQL / MariaDB) are system objects (next section).

## System objects

The tables, views, functions and procedures of the system schemas, for completion after `FROM pg_catalog.`, `EXEC` or
`CALL sys.`, also without a connection. `object-lists/<engine>/<version>.yaml` (schema
`schemas/objectlist.schema.json`) is generated by `dbspecs objects` from every test target, also the boundary targets, as
administrator, never edited. Per object:

- `schema`, `name`, `kind` (table, view, table-function, function, procedure), `docs` (PostgreSQL and SQL Server only);
- `columns` (name and type), only in the lists, not in the bundle;
- `parameters` (name, type, `mode` out / inout, `optional`) and `returns`. An empty `parameters` means that the routine takes
  none. A routine without the field that is not internal has parameters the server does not tell;
- `internal`: it exists, but is undocumented or not meant for direct use. Completion hides it; it has no columns or parameters;
- `build_dependent` (SQLite): it comes with a compile option of the library. Its range in the bundle has no end, and its
  start is only the first version seen with it.

What the engines list:

- MySQL / MariaDB: `information_schema`, `mysql`, `performance_schema` and `sys`; the `x$` views are internal. The values of
  enum and set types are left out. Tables of plugins the image does not load are missing.
- PostgreSQL: the tables and views of `pg_catalog` and `information_schema`; the functions of `pg_catalog` are in the
  function list.
- SQL Server: `sys` and `INFORMATION_SCHEMA` of a user database. An object is internal when the reference has no page for it,
  or only one for Azure or Fabric. `optional` parameters are those with a default in the procedure's source; the procedure can
  still reject a call without them. The parameters of extended procedures (`sp_executesql`, `sp_prepare`) are unknown. Objects
  of `msdb` and `master.dbo` are not listed.
  `names` holds two sets of names that stand in a string: `time-zones` (`AT TIME ZONE '...'`) and `use-hints`
  (`OPTION (USE HINT ('...'))`).
- SQLite: the schema tables and the table-valued functions of the library (`pragma_*`, JSON), without schema.
- Manticore: the names `SHOW TABLES` lists for its `information_schema` emulation (`complete: false`); it answers more, such as
  `SCHEMATA` and `ROUTINES`. Sphinx has no system tables: no list.

**A name that is not listed is a hint, never an error**, also with `complete: true`: plugins, other editions and builds, and
releases between the listed ones have more. The bundle carries the `notes` of the newest list, which name what is missing.

How a consumer fills the slots of "Completion":

| Position | Candidates |
|---|---|
| `relation` after a system schema | its tables, views and table functions |
| `relation` without a qualifier | PostgreSQL: those of `pg_catalog`. SQLite: all. Elsewhere the schema names. SQL Server finds the table functions `fn_...` and the compatibility views (`sysobjects`, `sysprocesses`) too, but not `objects`, the `dm_...` views and functions or `INFORMATION_SCHEMA` |
| `function` after a system schema | objects of kind `function` (`sys.format_bytes` in MySQL) |
| `procedure` | objects of kind `procedure`: after `sys.`, on SQL Server `sp_...` and `xp_...` also without a schema. Manticore and Sphinx: the bundle has no list of what CALL takes (SNIPPETS, KEYWORDS, ...) |
| `argument` | the parameters in `signature`, or those of the client's own procedure |
| `time-zone`, `use-hint` | `names` on SQL Server. PostgreSQL: the view `pg_timezone_names` of the server (`time-zone` only) |

The columns of a system object come from the server as for any table, with `introspection.list-columns` and the system schema
(SQLite: `main`, also for table functions). Exceptions: that query has no variant for MySQL 5.6 and PostgreSQL 11, returns
nothing for SQLite's `sqlite_temp_master` / `sqlite_temp_schema`, and Manticore cannot tell the columns.

For proposals compare names ignoring case. Whether the server takes another spelling depends on it: MySQL on Linux finds
`mysql.user`, not `mysql.USER`; a SQL Server database with a case-sensitive collation finds neither `SYS.objects` nor `SP_WHO`.
What the login may read is for the server to say.

`dbspecs test --only objects` generates the list again and compares. `validate` checks the content of the lists and that the
inventory items the scope covers by `objects:<engine>` are in the newest one. The bundle's `objects` section merges the lists per
engine: `complete`, `notes`, the `versions` of the lists, and per object the fields of the newest version that has it, the
ranges it exists in (`versions`), and its parameters with their own `versions` where these differ from the object's: first those
of that newest version in their order, then the ones that are gone. A change of type or kind is not recorded: the newest counts
(MariaDB's `mysql.user` is a table before 10.4, a view since). Ranges follow the rule of "Data types".
`dbspecs show objects -e <engine> -v <version> [NAME]` shows the nearest list, with the columns.

## Server errors

Where in a statement the server says an error is (`errors/<engine>.yaml`, `location`; schema
`schemas/errors.schema.json`). A client hands the statement it sent and the error it got. The statement is the exact
text sent: one unit after client-side splitting (`GO`, `DELIMITER`), lexed with the session's settings. The error has:

- the code: the error number, or the SQLSTATE for PostgreSQL;
- the message text as the server sent it: PostgreSQL's primary message, the text of SQL Server's ERROR token, nothing
  a driver appends. Patterns apply to the message decoded as UTF-8, with invalid sequences replaced;
- the protocol's fields: `position` (PostgreSQL's P field) and `line` (the line number of SQL Server's ERROR token).
  Pass `line` only when the token names no procedure; an error from a function or procedure has no line for the
  statement.

The reference is `tooling/dbspecs/errors.py` (`locate`). Try it with
`dbspecs show errors -e ENGINE -v VERSION --sql ... --param code=... --param message=... [--param position=N | line=N] [--setting ...]`.

The rules of the engine version are tried in order. A rule applies when all of these hold:

- its `codes` contain the code (absent: any code);
- its `pattern` is found in the message (absent: any message; portable subset; written for the English messages);
- the line it reads is there (`line`, below).

The first rule that applies and gives a range is the answer; a `none` rule ends the search without one. Ranges are
those of the reference lexer's tokens:

| `kind` | Reads | Range |
|---|---|---|
| `near-text` | group 1: the statement's text from the error on (MySQL / MariaDB / Manticore / Sphinx `near '...'`) | the token where exactly that rest of the statement starts, ignoring trailing white space and the rule's `trailing` characters (MySQL / MariaDB strip `;`) on both sides. Only for a text the server may have cut (UTF-8 length at least `cut_after_bytes` minus 3, or ending with `ellipsis`, which is removed): the one token where the text starts, retried without up to three last characters (a cut inside a character). An empty text is the end. |
| `near-token` | group 1: one token's text (SQLite `near "x"`, SQL Server `near 'x'`) | the token with exactly that text, else the quoted name with that value, else the token with that text ignoring case. The first of these steps that finds any token decides, and only if it finds exactly one. |
| `near-token` with `name` | group 1: a name, possibly qualified, as the message spells it | the qualified name of the statement (its parts joined with dots, quoted parts by their value; never a part of a longer name) that equals it, else that equals it ignoring case, only if exactly one does. With `name: suffix`, a name the message qualified further counts too: MySQL's `dbspecs.t` takes `t`. |
| `position` | the `position` field: 1-based, in characters | the token at that character; inside a string token (a function body) the token of the string's text there; an unterminated comment there; else the next token, or the end |
| `end` | - (SQLite `incomplete input`, Manticore / Sphinx `unexpected end of file`) | the end |
| `unterminated` | - (SQL Server's unclosed quotation mark or comment) | the last unterminated string, quoted name or comment |
| `none` | - | no range |

- **Tokens.** White space and comments are never a range (except an unterminated comment, as above). The end is an
  empty range right after the last token.
- **`line`** (near-text / near-token) keeps only tokens on that line. It is group 2 of the pattern (`group`) or the
  `line` field (`field`); without that line the rule does not apply. Lines end at LF only: SQL Server and MySQL do
  not count a lone CR. They count from the statement's first line, or with `lines_from: first-non-space` from its
  first line that is not blank (MySQL).
- **White space** is ASCII only: space, tab, LF, VT, FF, CR.
- **Offsets** in the answer are UTF-8 bytes.

**`hint`.** Rules marked `hint` locate an object the message names, not a position the server sent, and the answer
says so (`hint: true`). The error can come from a body the statement ran: a stored function, a trigger, a view,
dynamic SQL, a prepared statement, or on SQL Server 2017 a function, which it reports without a procedure name. The
range is then a same-named token of the statement, which is not where the error is. A client may show such a range
as a weaker hint.

**Unknown location.** In these cases the location is unknown:

- the messages are in another language (MySQL / MariaDB `lc_messages`, SQL Server's session language): no pattern
  matches. PostgreSQL's `position` needs no message.
- MySQL / MariaDB send a four-byte character as `?`, so a near text containing one is not located.

`tests/errors/<engine>-errors.yaml` (schema `errors-test.schema.json`) provokes the errors. Each statement must fail on
every target with `code`, and the rules applied to what the server sent must give the range marked with « » (no
marks: unknown) by the rule `rule`. `validate` checks:

- the rules: patterns and their groups, which fields go with which kind;
- that some case names every rule, and that the cases fit their rules;
- the errors the servers sent in the last test run (`dist/verification.json`), replayed against the current rules.

`dbspecs test --only errors` runs the cases and keeps each error as sent in the results (`texts`). `build` puts those
into `dist/fixtures.json` (`errors`), so a consumer can replay the rules without servers.

### Error catalogue and classes

What an error is, for a client that reconnects on a lost connection, offers a retry after a deadlock or says
"duplicate key" without a table of numbers per engine.

**Error lists** (`error-lists/<engine>/<version>.yaml`, schema `errorlist.schema.json`) hold every code of a version
with its symbolic name, generated by `dbspecs error-codes` and never edited. No message texts are copied.

| Engine | Source | Fields |
|---|---|---|
| MySQL | the comp_err message file at the build commit (`share/messages_to_clients.txt`, before 8.0.19 `share/errmsg-utf8.txt`, before 8.0 `sql/share/errmsg-utf8.txt`; codes from 10000 are error-log messages, left out) and the client library's `include/errmsg.h` | `name` (`ER_DUP_ENTRY`), `sqlstate` where the file gives one; `kind: client` for the client library's codes (2000-2999: `CR_SERVER_LOST`) |
| MariaDB | `sql/share/errmsg-utf8.txt` and Connector/C's `include/errmsg.h` (the libmariadb submodule at the build commit) | as MySQL; client codes 2000-2999 and 5000-5999 |
| PostgreSQL | `src/backend/utils/errcodes.txt` | `code` is the SQLSTATE, `name` the condition name (`unique_violation`); `kind: warning / success` for classes 00-02; `sqlstate_classes` titles |
| SQL Server | `sys.messages` (language 1033) of the server | `severity` (20 and up: the connection ends); no names |
| SQLite | `src/sqlite.h.in` | primary and extended result codes (`SQLITE_CONSTRAINT_UNIQUE` = 2067) |
| Manticore, Sphinx 2 | searchd's MySQL error enum | the few codes it sends; nearly every error is 1064. Sphinx 3 publishes no sources: no list |

Entries a version no longer sends (MySQL `OBSOLETE_*`, MariaDB `ER_UNUSED_*`) are left out. A version is looked up by
the rule of the keyword lists; Sphinx 3, which has no list, therefore gets the Sphinx 2 list, whose few names may
differ. The bundle (`error_codes.<engine>`) merges the lists: one entry per code and set of fields, with the version
ranges it has them in, since engines rename and reassign codes (MySQL 4168 has two names). Resolve the server version
to a listed version first, then take the entry whose ranges contain it.

**Classes** (`errors/<engine>.yaml`, `classes`) are curated: a rule gives the codes it matches a `class` and, where a
retry can succeed, `retry` (`statement`: only the statement was rolled back; `transaction`: the whole transaction
was). The reference is `tooling/dbspecs/errorcodes.py` (`classify`); try it with
`dbspecs show errors -e ENGINE -v VERSION --param code=... [--param message=...]`.

The rules in range are tried in order. A rule matches when all of these hold:

- the code is in `codes`, starts with one of `code_prefixes` (PostgreSQL SQLSTATE classes) or, with `extended`, has
  its low byte in `codes` (SQLite extended codes); a rule without codes takes any code;
- the error's severity reaches `min_severity` (SQL Server: the ERROR token's severity, passed as `fields.severity`,
  else the message's default from the list; 20 and up ends the connection whatever the number);
- its `pattern` is found in the message (without a message such a rule does not match).

The first match gives the class; no match is `other`. Some codes stand for errors of different kinds, so the message
decides, and with messages in another language (or none) those errors fall to the next rule or `other`:

- PostgreSQL 57014: statement timeout or cancel request.
- SQL Server 547: foreign key or check constraint.
- MySQL 1290: read-only, or another server option.
- SQLite SQLITE_ERROR (1): syntax, unknown or existing object.
- Manticore and Sphinx: 1064 for nearly everything.

The classes:

| Class | Meaning | What a client does |
|---|---|---|
| `connection-lost` | the session is gone (killed, timed out, server shut down; also the client library's lost-connection codes) | reconnect; the transaction is lost |
| `deadlock`, `serialization` | the transaction was rolled back to resolve a conflict | retry the transaction |
| `lock-timeout` | a lock was not granted in time (lock wait timeout, NOWAIT, SQLITE_BUSY) | retry (see `retry`) |
| `timeout` | the statement ran longer than a server limit | |
| `canceled` | the statement was ended on request (KILL QUERY, cancel) | |
| `duplicate-key`, `foreign-key`, `not-null`, `check` | a constraint | |
| `invalid-data` | a value the column or operation cannot take (out of range, conversion, division by zero) | |
| `permission`, `authentication` | missing privilege; login refused | |
| `syntax`, `unknown-object`, `already-exists` | the statement, a name that does not exist, a name that does | |
| `read-only` | the server, database or transaction does not allow writes | |
| `out-of-resources` | memory, disk, connections | |

`tests/error-classes/<engine>-classes.yaml` (schema `error-classes-test.schema.json`) provokes the classes on every
target. A scenario runs steps in one or more sessions: `{{session.b}}` is session b's id, a `background` step runs
in a thread while the next ones go on (the blocked half of a deadlock), and `users` log a session in as another user.
At least one step must fail, every error must carry one of the scenario's codes, and `classify` must give its class
and retry. A step with `expect` checks the session afterwards and shows what `retry` claims: after MySQL's 1205 the
session's earlier write is still there and the statement succeeds once the lock is free; after PostgreSQL's 55P03 the
next statement fails with 25P02; after SQL Server's 1205 `@@TRANCOUNT` is 0. A scenario whose errors carry no code
checked nothing: the result is a skip when the driver gives no codes at all (SQLite before Python 3.11), else a
failure. `validate` checks:

- that every code of a rule is in every error list of its range;
- that a scenario provokes every code of a rule, or the rule names its `sources` (out of memory, disk full, the
  codes of a rule that only some scenarios reach);
- the scenarios: their codes and classes fit a rule, and a scenario with `retry` has a step with `expect`.

`build` puts the errors the targets sent into `dist/fixtures.json` (`error_classes`).

## Syntax diagnostics

What the grammar of a statement says about it: where it stops, what it expected there, and how sure that is. Reference:
`tooling/dbspecs/diagnostics.py` over the matcher in `ebnf.py`; `dbspecs show diagnose -e <engine> -v <version> --sql ...` checks
every statement of the input with the grammar of its class ("Statement classification"), `dbspecs show syntax <id> ... --sql`
one statement against one grammar.

| Field | Meaning |
|---|---|
| `status` | `ok`; `error`: the server rejects the statement, whatever follows the range; `incomplete`: right so far, but it ends too early; `unknown`: the grammar stops there but cannot be sure |
| `code` | `unexpected-token`; `reserved-word` (a reserved word where a name fits: with quotes it would be one, or something is missing before it: `SELECT a, FROM t`); `unexpected-end`; `unterminated` (a quote or comment without its end) |
| `start`, `end` | the token (a variable or parameter as a whole), for `unexpected-end` an empty range after the last token; UTF-8 bytes in `show` |
| `expected` | the tokens that fit there, in the notation of the grammars: `'FROM'`, `','`, a built-in by its name with its role (`label:table`, "Name roles"), `end` when the statement can end there |
| `reason` | of `unknown`: `loose` (a way through `expression` / `tokens` / `token` leads there), `settings` (the session's parser reads another grammar), `coverage` (the grammar's level at that version is `incomplete` or `unknown`), `no-grammar` (no spec for the class; no range) |
| `severity` | `warning` from the grammar's entry (optimizer hints) |

A client shows `error`, shows `incomplete` only when the user is not typing at the end, and leaves `unknown` to the server. While
the user types, it does not show an `error` (of any code) when no white space lies between its start and the cursor: that is the word
being typed (`SELECT a FROM t WHE`, `SELECT a FROM as`, `SELECT $::`).

**One statement against one grammar.** The matcher follows every way through the grammar from left to right and tries a
terminal only where the tokens before it matched. The furthest token a terminal was tried at is the one the grammar cannot
take; all terminals tried there are `expected` (`end` where the start rule ends): built-ins, then quoted tokens, each by code point, then
`end`. What B of `A - B` tries does not count, and what B takes away again stays in `expected`.

- The ways through a loose built-in are kept apart from the others. The status is `unknown` when one of them reaches the
  furthest token, or when a loose built-in in B of `A - B` ruled something out anywhere. A loose run that ends inside open
  parentheses expects `')'` at the end of the input. `reason` is the first that holds of `settings`, `coverage`, `loose`.
- When only `'.'` is expected and the token before is an unquoted reserved word not after a `.`, the word is the error: the
  grammar took it as a qualifier (`CHECK TABLE left`). As the last token of the text it is `incomplete`, since `left.t` would be right.
- `reserved-word`: the token is a word, a name built-in, with any role (`identifier`, `unreserved_identifier`, `plain_identifier`, `word`) is
  among the expected, and with the word as a quoted name the grammar gets past the token after it. Not in embedded languages.
- Trailing `;` are not part of the statement. When it ends too early, they are matched too: the first belongs to a routine's
  body (then `incomplete`), or it is the `unexpected-token`. In a fragment (`wrap`) a `;` is a token like any other.
- A quote or comment without its end is `unterminated`, unless the dialect allows it (`may_stay_open`) or the grammar
  already stops before it, more than one token away (the token before may be one with it: `U&"x" UESCAPE '!`).
- The session's settings apply to the lexer (`ANSI_QUOTES`). Under a condition of the lexical spec's `other_grammar` (MariaDB
  `sql_mode=ORACLE`) the server parses another grammar: whatever is not `ok` is `unknown` with the reason `settings`.

**The statements of a unit** (what a client sends; reference `diagnose_unit`). The unit is lexed once, as a whole: its tokens are divided, never
its text (a statement may stand in an executable comment, `/*!40000 ALTER TABLE ... */`).

1. The next statement and its class come from "Statement classification", with the trailing `;` up to the next word. A `SET STATEMENT ... FOR`
   in front is skipped unchecked; a WITH clause or parenthesis is part of the statement.
2. The grammar is that of the class: the syntax spec of that id with an entry for the engine whose range has the version and that has no `wrap`
   and no `lexical`. Without one: `unknown`, `no-grammar`.
3. The class comes from the first words and can be wrong while they are typed (`SET TRANSACTION` before `ISOLATION`, `BEGIN NOT` before
   `ATOMIC`). When the answer is `error` or `incomplete` (but not `unterminated`), all other such grammars of the engine are asked: one that says `ok` wins; else
   the one that gets furthest, and at the same token `incomplete` before `error`. The `expected` of all that end there `incomplete` are united. Almost all
   grammars stop at the first word, so this is cheap. When no rule gives a class, the same is done, and only `ok` and
   `incomplete` count.
4. T-SQL needs no `;` between statements. In a batch, an `error` ends the statement instead when `end` is expected at a word that starts a statement (a
   rule of the classification matches there and does not begin with `<name>`): the statement is `ok`, and the next one begins at that word.
5. An `error` in the last statement, without `;`, is `unknown` (`no-grammar`) when its words, the last one perhaps unfinished, are the
   start of a `match` whose class has no grammar (`OPEN SYMMETRIC` before `KEY`).

**How exact it is.** `validate` sends every valid example through `diagnose_unit`, whole and cut off at three tokens and inside one: never an
`error` (inside a token: none but the word being typed). The position is that of the server's own error in more than nine of ten invalid
examples whose message has one (SQL Server 85 %, Manticore 81 %). Otherwise it is mostly a token earlier, where the server's parser covers more forms
(`CREATE OR REPLACE «TABLE»` in MySQL, here `«OR»`), sometimes later, where a grammar is loose. An `error` can be wrong in one known case: MySQL and
MariaDB take the name of a built-in function with a space before the parenthesis as that of a stored function, the grammars do not see the space. With a
function of the user's own named SUM, `SELECT SUM (1, 2)` runs.

**The corpus** (`tests/diagnostics/*.yaml`, `schemas/diagnostics-test.schema.json`, `diagnostics` in `dist/fixtures.json`): `« »` mark the range. A case with
`syntax` is checked against that grammar, one without is a unit: `statements` is their number, the answer that of the first one that is not `ok`; `settings` are the
session's. `validate` compares the answer at every tested version. `test` sends the text: an `ok` one must run, every other one must give a syntax error at the marked range.
`server` says where the server differs: the text with its range, or `none` (its error has no unique place), `runs`, `other-error` (rejected, not for its syntax).
SQL Server names the last token when a statement ends too early.

## Statement classification

What kind of statement a unit is, and what a client needs to know about it before it sends it
(`statements/<engine>.yaml`; schema `schemas/statements.schema.json`): whether to open a result tab or say "n rows
affected", whether the statement may be wrapped in a transaction, whether it ends the open one, whether it changes
the current schema. The reference is `tooling/dbspecs/statements.py` (`classify`, `classify_unit`); try it with
`dbspecs show statement -e ENGINE -v VERSION --sql ...` (each unit of the script, each statement of a batch).

The input is one unit as a client sends it (after splitting), lexed with the session's settings (after a unit that
changes a lexing setting, `changes_setting` in the split, read the new value back before classifying the next one).
Client commands (`\c`, `DELIMITER`) are no statements. Comments, executable-comment markers and terminators around
it are skipped, then the `prefix`: MariaDB `SET STATEMENT var = value [, ...] FOR` (`set_statement`; the facts are the
inner statement's), opening parentheses (a parenthesized query) and a WITH clause, `WITH [RECURSIVE] name [(columns)]
AS [[NOT] MATERIALIZED] (...)` repeated after commas (PostgreSQL also `SEARCH ...` / `CYCLE ...` up to the next CTE or
one of `after_with`). The main statement starts there and ends at the first terminator outside parentheses (a unit
can be a compound statement whose body holds terminators; only the words before the first one count). A rule matches
when:

- one of its `match` sequences fits the words at that start. A word compares with an unquoted word token in upper
  case (a system variable such as `@@session.autocommit` by its name; quoted names and literals never match);
  punctuation and operators compare by their text (`"="`, `":"`). An element may be a list of alternatives,
  `"<name>"` (any unquoted word or quoted identifier), `"<variable>"` (a user or local variable, `@x`; not a system
  variable) or `"*"`: a gap of up to 12 tokens up to the first token that fits the next element (no backtracking). A
  gap crosses an empty pair of parentheses (`CURRENT_USER()`), but no other opening parenthesis, no terminator and
  not the words `AS` and `CREATE`, which start a body or an embedded statement (`CREATE OR REPLACE ALGORITHM = MERGE
  VIEW` fits `[CREATE, "*", VIEW]`, `CREATE SCHEMA s CREATE VIEW v ...` does not);
- one of its `contains` words occurs on the statement's parenthesis level (`SELECT ... INTO`, `... RETURNING`), and
  none of its `not_contains` words does. The level is depth 0, or for a parenthesized query the level its closing
  parenthesis leads to: `(SELECT 1) UNION (SELECT 2) INTO @x` contains INTO, the words of `(SELECT 2)` do not count;
- the version is in its range.

**Batches.** Where the unit is a batch of statements (`batch`, SQL Server: everything up to `GO`), `classify_unit`
splits it into statements and classifies each; `classify` answers for the first. A statement ends at a terminator
outside parentheses and outside blocks: `batch.blocks.open` words open one (BEGIN, CASE) unless followed by a
`not_open_before` word (BEGIN TRANSACTION), `close` words close one unless followed by a `not_close_before` word (END
CONVERSATION). A statement that starts with a `continues` word belongs to the one before (`IF ... ; ELSE ...`), and
a statement of a `rest_of_batch` rule takes the rest of the batch (CREATE PROCEDURE: the body). T-SQL does not need
terminators, so statements not separated by one stay one statement, classified as the first; a client that needs
the facts of every statement must not rely on more than the terminators. For the batch, rows is yes if any statement
returns rows.

The first rule that matches gives the class and the facts; no rule: an unknown statement. The class is the syntax
spec id where one exists (`dml.select`, `ddl.create-table`); other statements get an id of the same form
(`ddl.drop-table`, `admin.show`). The facts:

| Fact | Values |
|---|---|
| `rows` | `yes` - a result set; `no`; `depends` - on the arguments or the called routine (CALL, EXECUTE, PRAGMA) |
| `writes` | `no`; `data` - rows; `schema` - objects, privileges, persisted settings; `depends` |
| `transaction` | `transactional` - runs inside an open transaction, ROLLBACK undoes it; `non-transactional` - runs, ROLLBACK does not undo it, the transaction stays open; `implicit-commit` - commits the open transaction (MySQL / MariaDB DDL); `not-allowed` - fails inside a transaction block (PostgreSQL VACUUM, SQL Server CREATE DATABASE); `control` - begins, ends or marks a transaction; `depends` |
| `changes` | session state besides data: `current-schema` (USE, SET search_path, ATTACH), `settings`, `transaction` |

Where a fact depends on the words, rules split (MySQL `CREATE TEMPORARY TABLE` does not commit, `CREATE TABLE`
does). A WITH clause with data-modifying statements (PostgreSQL) gives the main statement's class, whose facts then
understate the writes.

`validate` checks, per engine:

- every syntax spec with a grammar for the engine is a class, or is listed in `syntax_parts` (a grammar of a clause
  or an embedded language);
- the alternatives of the inventory's statement productions (named per engine in `validate.py`,
  `STATEMENT_PRODUCTIONS`: MySQL `simple_statement`'s productions, MariaDB `verb_clause`'s and the compound
  statements, PostgreSQL `*Stmt`, SQLite `cmd`): their leading words (up to three, nonterminals resolved one level, an
  `opt_` one also left out) start with a word some rule starts with, or one in `not_statements` (statements of stored
  programs only), and some rule classifies them. This proves every statement form has a rule, not that its class or
  facts are right; SQL Server, Manticore and Sphinx have no statement productions;
- every case of `tests/statements/` classifies as it says at every tested version, and every rule is named by a case.

`tests/statements/<engine>-statements.yaml` runs each case on every target. The class and rule must match. A case
that runs must show the rule's facts on the server:

- `rows` yes / no: whether a result set came back;
- `transaction`: the case runs after `begin` and a marker row; then ROLLBACK. Afterwards the marker is gone
  (`transactional`, `non-transactional`) or still there (`implicit-commit`). A `not-allowed` statement must fail
  inside the transaction and succeed outside it.
- `effect` counts what the statement made: more than 0 right after it in its own session (so it did something), 0
  after ROLLBACK for `transactional`, more for the others. `effect_gone` counts what it removed (0 right after it,
  back after ROLLBACK for `transactional`). The count after ROLLBACK runs in a new session, or with `effect_session`
  in the statement's own (variables, temporary tables, cursors, settings); a query that fails counts 0.
- `error: true`: the statement fails on the test servers (no replication source, no plugin); its transaction facts
  are still checked (MySQL commits before a statement that commits implicitly fails).
- `statements`: the class and rule of each statement of a batch; the batch returns a result set if any of them
  returns rows (no transaction check).

`run: false` cases are classified only (statements that stop the server or need replication). `build` puts the cases
into `dist/fixtures.json` (`statements`).

## Connecting

What a client has to know before any SQL runs: which fields its connection form offers, which authentication methods it
must implement, whether the server takes TLS, and what a refused connection means. `dbspecs show connection -e mysql -v 8.4`
prints the resolved answer. The data has two parts:

- **The protocol** (`protocols/<id>.yaml`) says what the wire format allows. `connection.parameters` lists what a client
  can send, with a neutral `id` that is the same in every protocol (`user`, `password`, `database`, `application-name`,
  `charset`, ...), the field that carries it (`wire`, and `wire_values` where a number stands for the value), the longest
  value (`max_length`: a longer one is `cut` silently or the connection is `refused`, so check first) and whether it is
  `secret`. `connection.tls` says how TLS starts. `authentication` lists the methods.
- **The engine's profile** (`engines/<id>.yaml` `protocols[].connection`) says what the server does with it. `effect` of
  a parameter: `used`, `ignored` (accepted without effect) or `refused`. `rejects` has values the server refuses the
  connection for, with the error code; `refusals` has the other reasons (see below).

Versions work as everywhere (`since` inclusive, `until` exclusive, the last match wins). **No entry means unknown**, not
unsupported: a method without an entry for the engine, a parameter or `direct_tls` without one for the version. `sources`
says how an entry is backed; without it, `dbspecs test` checks the entry on every target.

**Authentication.** `default_authentication` is the method the server names first; an engine without the field (`tds`) names
none. The account decides in the end: the server can ask for another method during the login. A client therefore applies the
rules below to the method it is **asked for**, not to the one it expected, and shows the name of one it does not have.
`partial` means that the method needs something first: a plugin, a setting, a line in `pg_hba.conf` (the note says what).

`secret` says how the password travels:

| `secret` | What is sent | Send it only |
|---|---|---|
| `challenge` | an answer computed from the password that does not help a listener | always possible; TLS still protects the session |
| `weak-challenge` | the same, but a listener can guess the password from it offline | over TLS, or in a network the user trusts |
| `cleartext` | the password itself | over TLS with a checked certificate |
| `cleartext-or-rsa` | the password over TLS, else encrypted with the server's RSA key | over TLS with a checked certificate, or with a key the client already has; never with a key fetched unasked |
| `token` | an access token | over TLS with a checked certificate |
| `none` | nothing: a certificate, a ticket or the operating system names the user | depends on the method |

"With a checked certificate" matters: without the check, someone in between can end the TLS connection, ask for a cleartext
method and read the password. A client that allows it with `prefer` or `require` should make the user confirm it.

**TLS.** The modes are neutral; a client maps them to the options of its library:

| Mode | Encrypted | Certificate checked | Falls back to plain text |
|---|---|---|---|
| `disable` | no | - | - |
| `prefer` | if offered | no | yes |
| `require` | yes | no | no |
| `verify-ca` | yes | issuer | no |
| `verify-full` | yes | issuer and host name | no |

The verify modes need the certificate of the issuer from the user or the system. With `client_certificate: true` a client
also offers a certificate and its key; both are files on the client, not values on the wire, so they are no parameters.

`tls_offered` is `by-default`, `when-configured` or `never`; `by-default` means the settings of the official image. The
certificate there is one the server made: `verify-full` fails with it, `verify-ca` works only with the server's own issuer
(MySQL). MariaDB clients from 11.4 on check such a certificate with the password instead (note in the MariaDB profile).
`direct_tls` says whether the server takes TLS from the first byte, with the ALPN name `direct_alpn` of the protocol.
`tls_query` tells whether the session is encrypted; an error of that query (SQL Server: a missing permission) means
"unknown", not "no".

**Refused connections.** `refusals` lists why a well-formed connection fails, with the code: `host-not-allowed`,
`too-many-connections`, `password-expired`, `account-locked`, `tls-required-by-server`, ... `when` says where the error
arrives: `greeting` (instead of the server's first answer, before the client has sent anything), `login` or `statement` (the
login succeeds, the first statement fails). `code: null` is a connection the server closes without a word. Several cases can
share a code, also with a wrong password (MySQL 1045, PostgreSQL 28P01): show them as possibilities. `errors/<engine>.yaml`
gives the codes their class.

Not covered: Unix sockets, named pipes and their methods (`auth_socket`, `peer`), connection pools, logins with several
factors beyond a note, and the option names of client libraries (`sslmode`, `Encrypt`): those belong to a library and its
version, not to the server.

## Queries and templates

How a consumer runs a query contract (`schemas/query.schema.json`) and renders an operation template
(`schemas/operation.schema.json`). The reference implementation is `tooling/dbspecs/specs.py` (`query_sql`,
`placeholders`, `apply_transform`, `quote_identifier`, `quote_literal`, `render`, `implementation_for`,
`operation_sql`), used by `dbspecs test` and reachable as `dbspecs show query ID -e ENGINE -v VERSION --param
NAME=VALUE [--rows FILE] --json` and `dbspecs show operation ID -e ENGINE -v VERSION --param NAME=VALUE --json`.
Lexing and quoting use the server version and session settings as in "Lexing and splitting".

**Variant.** The variant for a server is the last one with its `engine` whose range contains the version. None means a
gap (`gaps`), or no feature at all if the engine is in `not_applicable`.

**Quoting.** An identifier is quoted with the identifier quote whose `open` is `preferred_quote` and that has no
`prefix`, `prefix_pattern` or `tag` and applies; with a `double` escape, `close` inside the name is doubled. A string
value is quoted with the string quote whose `open` is `'` and whose `kind` is `string` and that has no prefix or tag
and applies: if a `backslash` escape applies, backslashes are doubled first; then `'` is doubled if `double` applies,
else escaped with a backslash. A value that cannot be written this way (`close` in it without an escape) is an error,
not a silent change. A `qualified-identifier` is split at `.` and each part quoted.

**Templates** (variant SQL with `inline_parameters`, operation templates): `{{#name}}...{{/name}}` keeps its content
if the parameter is set (present, not null, not empty, not false), `{{^name}}...{{/name}}` if it is not; sections do
not nest. Then `{{name}}` is replaced by the value, quoted per its kind (`identifier`, `qualified-identifier`,
`string-literal`; `integer` and `sql-fragment` as they are); a missing value is an error.

**Operations.** The implementation for a server is the last one of the engine whose range contains the version; none,
or one with status `unsupported` / `unknown`, means the operation is not available. `method: protocol` names a client
library call (`protocol_call`) instead of SQL. Otherwise each of `steps` (or the one `template`) is rendered as a
template; a step that renders to nothing but whitespace is left out, and the others are sent in order, each as its
own statement (batch). Values are text: a `boolean` is `true` or `false` and only opens sections; an `integer` is a
decimal integer (`[+-]?[0-9]+`, written as given); anything else is an error, as is a value for a name the operation
does not declare. A parameter is set if it is present, not null, not empty and not false; every parameter in
`requires` must be set. `result_column` names the column (by name or 1-based position) of the last result that holds
an operation's text result (DDL).

**Placeholders.** After the inline parameters are substituted, the SQL is lexed. Outside quoted identifiers, strings
and comments (an executable comment that does not apply is a comment), a placeholder is `:` followed by a name
(`[A-Za-z_][A-Za-z0-9_]*`, the longest run) where the `:` is not directly preceded by `:` or a character of
`[A-Za-z0-9_]`: `::text`, `:=` and `a[1:n]` hold none. A consumer replaces each with its driver's style: positional
(`?`) takes the values in order of occurrence (a name used twice, twice); numbered (`$1`) numbers the names in order of
first occurrence.

**Transform.** Without `transform` the SQL returns the contract's columns. With it, every raw row (column name to value,
names compared exactly) gives one contract row, followed by the `extra_columns` copied raw. Raw values are text or
NULL, as a client reads them from the wire (numbers in decimal). A rule computes one column:

- `column`: the raw value, with at most one of these: `map`: the mapped value (a value not in the map, NULL included,
  is an error); `equals`: true if the value is not NULL and equals the text, else false; `contains`: true if the value,
  split at whitespace, holds the word (NULL: false); `empty_as_null`: an empty value is NULL. Before any of them,
  `null_if`: a value equal to the text is NULL (a "not reported" sentinel such as `-1`). A raw column the row does not
  have is an error.
- `param`: the query parameter's value. `const`: the value, possibly null. `row_number`: 1 for the first raw row.

**Pivot.** A variant with `pivot: {name, value}` returns name / value rows (SHOW TABLE ... STATUS). Before the
transform they are folded into one raw row: each row's `name` column value is a column name, its `value` column value
that column's value. Names are compared exactly, case included; values are taken as they are (sentinels such as `-1`
or `N/A` need `null_if`). A name the engine does not report reads as NULL (for the rules and `extra_columns`), so a
`map` rule on it is an error, as for any NULL not in the map; no raw rows give no row; a name twice, a NULL name, or a
raw row without the `name` / `value` column, is an error. A pivot variant has no `row_number` rule.

The result has the contract column's type: the text for an `integer` column is a decimal integer (anything else is an
error). `validate` checks that rules fit their column: `equals` / `contains` only for `boolean` columns, a plain
`column` or `map` only for `string` / `integer` ones.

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
uv run dbspecs keywords --target mysql-8.4    # regenerate generated lists: keywords, types, functions, error-codes
uv run dbspecs inventory --target postgresql --extended        # inventory/<engine>/<version>.yaml
uv run dbspecs inventory-diff mariadb 11.4.13 11.8.9           # grammar items added / removed
```

`show` resolves specs for one engine/version (capabilities, query variants, templates,
version-filtered grammars, a full `profile`), as text or `--json`; see `dbspecs show -h`.

`test` checks the specs against real servers; see [Testing](#testing).

## Testing

`uv run dbspecs test [--target T]... [--extended] [--only KIND[:ID]]... [-j N] [--full] [--resume] [--no-cache]`

Each target in `tests/targets.yaml` is a throw-away container (SQLite: a worker in a `python:*-slim`
image, or the local Python). Against it, `test` runs:

| Kind | What it checks | Result ids |
|---|---|---|
| `probe` | capability probes: a probe succeeds exactly when the capability is supported / partial | `<capability>`, `<capability>#<probe name>` |
| `test` | test cases in `tests/cases/` (queries against their contract, operations by their effect, roundtrips) | `<case>` |
| `syntax` | every syntax example: grammar and server agree with `expect` | `<syntax>#<example position>` |
| `keywords` | the stored keyword list still matches the server | `<engine>` |
| `types` | the stored type list still matches the server (README, "Data types") | `<engine>` |
| `functions` | the stored function list still matches the server (README, "Functions") | `<engine>` |
| `objects` | the stored list of system objects still matches the server (README, "System objects") | `<engine>` |
| `inventory` | an inventory exists for the server version | `<engine>` |
| `protocol` | the protocol profile's type codes and flags (`type_probe`) | `<protocol>.type-mapping` |
| `connect` | the server's first answer (method, TLS, capability flags); sessions with, without and with direct TLS; each method with an account of its own (MariaDB: after installing its plugin); every parameter with an `example` (compared with a session without it) or `rejects`; refused logins (README, "Connecting"). What needs another server or client is a `skip` with the reason | `<protocol>.greeting`, `.tls`, `.direct-tls`, `.authentication.<method>`, `.parameter.<id>`, `.refusal.<case>` |
| `ident` | `version_pattern` and the full engine detection (README, "Engine detection") | `identification`, `<protocol>.detection` |
| `split` | scripts in `tests/split/`: the reference splitter gives the expected units, and every unit runs on the server | `<test>` |
| `highlight` | scripts in `tests/highlight/`: the token classes at the server's version, and the script runs on the server (README, "Highlighting") | `<test>` |
| `completion` | cursor positions in `tests/completion/`: the answer at the server's version, and every completed statement runs on the server (README, "Completion") | `<test>` |
| `diagnostics` | statements in `tests/diagnostics/`: status, range and expected tokens at the server's version, and the server's own error at the same place (README, "Syntax diagnostics") | `<test>` |
| `name-roles` | names in the examples replaced by one that does not exist: what the server misses fits the role (README, "Name roles"); one target per engine | `<engine>` |
| `errors` | statements in `tests/errors/`: the server's error code, and the range the location rules give (README, "Server errors") | `<test>` |
| `error-classes` | scenarios in `tests/error-classes/`: the errors provoked, their codes and the class the rules give (README, "Error catalogue and classes") | `<test>` |
| `statements` | statements in `tests/statements/`: the class and rule, and the rule's facts on the server (README, "Statement classification") | `<test>` |
| `error-codes` | an error list exists for the server version; SQL Server's still matches sys.messages | `<engine>` |

`test` runs `validate` first; it skips it when no source file changed since the last successful
`validate` (fingerprint in `dist/.validated`). Exit code 1 means at least one result failed; the
failures are listed again at the end of the output.

Every command parses the YAML files through a cache in `dist/.cache/yaml/` (one pickled document per
file, reused while its size and mtime are unchanged): loading all specs takes about a second instead of
about 40. `DBSPECS_NO_CACHE=1` parses without it; deleting the folder is always safe.

Options:

- `--target T` (repeatable): a target id (`mysql-8.0.34`) or an engine (`mysql`). Without it, all targets.
- `--extended`: include `tier: extended` targets (older versions, range boundaries). A target named
  by id always runs.
- `--full`: run the whole suite on `role: boundary` targets too (see "Boundary targets and staging").
- `--only KIND[:ID]` (repeatable, `fnmatch` patterns): run only these checks. `syntax:dml.update`,
  `probe:dml.*`, `test:ddl-roundtrip*`, `keywords`. `capability:` is an alias for `probe:`.
  `query:<id>` and `operation:<id>` select the test cases that use a matching query or operation.
- `-j N`: test N targets at once. Each target is a container; SQL Server needs about 2 GB of memory, MySQL /
  MariaDB keep about 250 MB of data in memory besides the server itself (see "Containers").
  Under heavy load a slow server start can fail a test (Manticore's Buddy, which runs RENAME, comes up
  after the daemon). Rerun that target alone before you change a spec.
- `--resume`: continue the last run after it was interrupted (crash, disk full, Ctrl-C). Every run
  records an id and its selection (`--only`, `--extended`) in `dist/.test-run.json` and stores the id in
  each target file it writes. With `--resume` (and the same `--only` / `--extended` / `--full` options; anything
  else is refused), targets whose file carries that id are skipped and listed; the others run as part
  of the same run, so `--resume` can be repeated. A finished target counts even when it failed; rerun
  it with `--target`. Any run without `--resume` starts a new run, also one with only `--target`.
- `--no-cache`: send every syntax example to its server instead of reusing stored answers (see "Syntax result
  cache"); the answers are stored again.

Containers: every container is labelled `dbspecs` (a `test` run adds `dbspecs.run=<run id>`) and is
removed together with its anonymous volumes (`rm -f -v`) when its target is done. The data directory of MySQL /
MariaDB is a tmpfs (`MEMORY_DIRS` in `servers.py`), since each DDL statement waits for the disk otherwise (120 statements:
0.2 s or less instead of 4 - 8 s). Ctrl-C removes the containers of the interrupted run; after a
hard kill, `--resume` removes them. Only containers of the own run are touched, never those of a
parallel run in another checkout. Images stay as a cache; volumes left by older versions of the runner:
`docker volume prune` (removes only anonymous volumes no container uses).

### Results

Results are kept per target in `dist/verification/<target>.json` and merged into
`dist/verification.json` (embedded by `build`) and `COVERAGE.md` after every run.

- A run with `--target` replaces the files of those targets only.
- A run with `--only` replaces only the selected results in each tested target's file and keeps the rest.
- Files are written atomically (temp file + rename): a write that fails, e.g. on a full disk, keeps
  the previous file. A file that is not valid JSON is ignored with a warning when results are merged.
- Syntax results are keyed by example position. Adding, removing or moving an example shifts the
  keys of all later examples of that syntax spec, on every engine. Then rerun the whole spec on all
  targets (`--extended --only syntax:<id>`), not just some engines.
- Do not run two `test` commands on one checkout at the same time: both write the same files and
  compete for memory. Use `-j` instead.

### Syntax result cache

Syntax examples are almost all of a run's results, and nearly all of the time goes into the servers (a connection,
the spec's setup, the example and the cleanup per example); the grammar check takes about a second per engine
version. Whether a server accepts an example does not depend on the grammar or on `expect`, only on the server and
on the statements sent. So `test` stores each server answer (accepted, or rejected with the first line of the error and the code and
message the server sent, which give the error class; a stored rejection without them counts as missing)
in `dist/cache/syntax-results/<target>.json` (local, not checked in), keyed by a hash of the setup statements, the
example as sent (after `wrap`) and the cleanup. A later run reuses the answer and checks only the grammar and the
expectation again; editing a grammar or an `expect` needs no server at all, a new or changed example runs alone.

- The file belongs to one server: the image id (for a locally built image the files of its build directory, since
  each rebuild gives a new id; its base image is assumed not to change what the server parses; for the local SQLite
  the interpreter, the Python and SQLite versions and SQLite's compile options), the engine's start options in
  `servers.py`, the target entry (without `role`, `tier`, `notes`), the installed driver versions (pymysql, psycopg,
  pymssql), for SQLite the source of `sqlite_worker.py`, and `CACHE_VERSION` in `tooling/dbspecs/syncache.py`. When
  any of them changes, the stored answers are discarded. Bump `CACHE_VERSION` when the way statements reach a server
  changes otherwise (connection settings, how setup / cleanup / examples run, `server_sql`). If a started server
  reports another version than the file, the file is dropped and the target fails: rerun it.
- Answers expire after 7 days, so every example meets its server again at least once a week, without a separate
  run. `--no-cache` forces it, e.g. after changes to the runner or the servers.
- When the selection of a target needs nothing but cached syntax answers (`--only syntax...`), its container does
  not start at all (the output says `server not started`); otherwise it starts on first use, once: a server that
  cannot start fails the target. A run that includes other kinds (probes, tests, the generated lists, every
  boundary target without `--only`) always starts the server and saves only the syntax round trips. Each target
  prints how many answers it reused and how many it ran; a failure whose server answer came from the cache says
  `(cached answer)`.
- A reused answer counts as tested: it was observed on exactly that server. Its result in
  `dist/verification/<target>.json` carries `cached: true`.
- Answers whose setup failed are never stored, nor a rejection after which the server takes no new connection (lost
  connection, crash, dead SQLite worker). A file that is not valid is ignored. Deleting the folder is always safe.

### Boundary targets and staging

Point releases that pin a version boundary would multiply the run time if each ran the whole suite. So:

- **Full-suite targets**: the GA (first stable) and the newest release of each series, and the `X.Y` latest tags
  (`mariadb-10.6`, `mysql-8.0`). A series with a single target is always full.
- **Boundary targets** (`role: boundary`, every other point release, e.g. `mariadb-10.3.17`): `test` runs only
  the specs that declare a version inside the interval (previous target, next target] of the same engine series,
  taken from the image tags (`X.Y` = newer than every point release of the series). A spec counts when any of its
  files has such a `since` / `until` (version ranges, syntax `expect` ranges, `by_version`, setup entries) or EBNF
  `@since` / `@until`; the files are the spec's own plus, for a syntax spec, the grammars its entry `uses`
  (recursively), for a test case, the queries / operations it uses,
  for split / highlight / completion the dialect's `lexical/` and `context/` files, for errors / error-classes /
  statements the engine's `errors/` or `statements/` file. Prose ("observed 11.4.13") does not count. The whole
  spec runs (all its examples), never a single example. The generated-list checks (`keywords`, `types`,
  `functions`, `inventory`, `error-codes`) and `protocol` / `connect` / `ident` always run. The output names the interval and
  the number of specs. `--full` runs everything; `--only` narrows the boundary selection further.
- A boundary run without `--only` replaces the target's file, so it holds only the boundary results.
  `COVERAGE.md` counts a result as tested when any target of the engine ran it, so the specs a boundary target
  skips are no gap.
- `validate` checks that a boundary target has an `X.Y.Z` image tag and a full-suite target in its series.

**Connection targets** (`role: connect`, e.g. `postgresql-18-tls`) are servers with other settings (`tls: true`: with a
certificate made when the image is built; PostgreSQL also with an account per method in `pg_hba.conf`). Only the `connect` checks run on them; the generators skip them.

How deep to bisect depends on the release model:

- **LTS series** (MariaDB 10.6 / 10.11 / 11.4 / 11.8, MySQL 8.0 / 8.4): bisect every known boundary down to the
  release and keep each boundary as a `role: boundary` target.
- **Short-lived or end-of-life series** (MariaDB rolling / short-term releases, MySQL innovation releases): GA and
  last release only. A spec boundary inside such a series stays unpinned; say so in a note (`observed X.Y.a
  without, X.Y.b with`) instead of adding targets.
- **No bisection** for engines whose minor releases never change syntax: PostgreSQL minor releases, SQL Server
  cumulative updates. One target per major version.
- **Offline first**: grammar boundaries come from the source-tag inventories (`dbspecs inventory --target ...`,
  `dbspecs inventory-diff <engine> <a> <b>`) before any container starts; bisect with images only for behaviour
  (wire flags, error texts, defaults) and to confirm the candidate versions the diff names.

### What to run after a change

Run `uv run dbspecs validate` after every change. Then the run below; with the syntax result cache, a selection
that includes `syntax` sends only new or changed examples (and expired answers) to the servers, so running a wider
selection costs little more than the syntax part it needs.

| Changed | Run |
|---|---|
| `syntax/<area>/<name>/` | `test --extended -j 4 --only syntax:<area>.<name>` (only one engine's grammar or `expect`, no example added or removed: `--target <engine>` is enough), plus every spec whose grammar `uses` it (`grep -rl 'uses:.*<area>.<name>' syntax/`) |
| `capabilities/<area>/<name>.yaml` | `test --extended -j 4 --only probe:<area>.<name>` |
| `queries/<area>/<name>/` | `test --extended -j 4 --only query:<area>.<name>` |
| `operations/<area>/<name>.yaml` | `test --extended -j 4 --only operation:<area>.<name>` |
| `tests/cases/<case>.yaml` | `test --extended -j 4 --only test:<case>` |
| `engines/*.yaml` identification, `protocols/*.yaml` `detection_order` | `test --extended -j 4 --only ident` (all targets of the protocol) |
| protocol `type_mapping`, engine `type_probe` | `test --extended -j 4 --only protocol --target <engine>` |
| protocol `connection` / `authentication`, engine `connection`, `tooling/dbspecs/connect.py` | `test --extended -j 4 --only connect` |
| `lexical/*.yaml`, `keywords/` | `test --extended -j 4 --only syntax --only keywords --only split --only highlight --only diagnostics` (the lexer and reserved words affect every grammar, the splitter and the token classes) |
| only `setting_changes` or `statements.blocks` in `lexical/*.yaml` | `test --extended -j 4 --only split --only 'test:*' --only highlight` (only the splitter reads them; setup scripts and highlight scripts are split too) |
| `tests/split/<test>.yaml` | `test --extended -j 4 --only split:<test>` |
| `tests/highlight/<test>.yaml` | `test --extended -j 4 --only highlight:<test>` |
| `tooling/dbspecs/highlight.py`, `context.py`, `context/<dialect>.yaml` | `test --extended -j 4 --only highlight --only completion` |
| `tooling/dbspecs/completion.py`, `tests/completion/<test>.yaml` | `test --extended -j 4 --only completion` |
| `tooling/dbspecs/diagnostics.py`, `tests/diagnostics/<test>.yaml` | `test --extended -j 4 --only diagnostics --only completion` |
| name roles in `dml.*` / `query.*`, `tooling/dbspecs/name_roles.py` | `name-roles`, read its output, then `test --only name-roles --only completion` |
| `errors/<engine>.yaml`, `tests/errors/<test>.yaml`, `tooling/dbspecs/errors.py`, `Server.error_info` in `servers.py` | `test --extended -j 4 --only errors` (the error rules read the lexer's tokens: also after lexer changes) |
| `errors/<engine>.yaml` `classes`, `tests/error-classes/<test>.yaml`, `tooling/dbspecs/errorcodes.py` (`classify`) | `test --extended -j 4 --only error-classes` |
| `statements/<engine>.yaml`, `tests/statements/<test>.yaml`, `tooling/dbspecs/statements.py` | `test --extended -j 4 --only statements --only diagnostics` (the rules read the lexer's tokens: also after lexer changes) |
| a new engine version, `tooling/dbspecs/errorcodes.py` (the generators) | `error-codes --target <engine>` (sources at the inventoried versions; SQL Server: `--extended` starts the targets), then `test --extended -j 4 --only error-codes --only error-classes` |
| `types/<engine>.yaml` | `dbspecs types --extended --target <engine>`, then `validate` (new spellings are probed only by regenerating) |
| `tooling/dbspecs/types.py` | `test --extended -j 4 --only types` |
| `tooling/dbspecs/functions.py` | `dbspecs functions --extended`, then `test --extended -j 4 --only functions --only highlight` |
| `tooling/dbspecs/objects.py` | `dbspecs objects --extended`, then `test --extended -j 4 --only objects` |
| a new target in `tests/targets.yaml` | `test --target <id>` (everything on that target) |
| `tooling/dbspecs/specs.py` query / operation / template / quoting code, `servers.py` placeholder translation | `test --extended -j 4 --only 'test:*' --only 'syntax:fulltext.*'` (test cases run every query and operation; quoting also wraps the embedded full-text examples) |
| `tooling/dbspecs/lexer.py` tokenizer (`Lexer`: everything above the `splitting` marker) | `test --extended -j 4 --only syntax --only split --only 'test:*' --only highlight` (the grammar checks match its tokens; setup scripts are split too) |
| `tooling/dbspecs/lexer.py` splitter only (`Unit`, `split`, `setting_changes`: below the `splitting` marker) | `test --extended -j 4 --only split --only 'test:*' --only highlight` (the grammar checks call only `Lexer.tokens`, never `split`) |
| `tooling/dbspecs/ebnf.py` (grammar matcher) | `test --extended -j 4 --only syntax --only diagnostics` |
| `tooling/dbspecs/validate.py`, `show.py`, `cli.py` (help, output) | `validate` only; no server test |
| `role: boundary` in `tests/targets.yaml`, `tooling/dbspecs/boundary.py` | `test --extended -j 4 --target <engine>` (the boundary selections of that engine's targets) |
| `syntax.py` `server_sql`, how `run_syntax` executes examples, connection settings in `servers.py` | bump `CACHE_VERSION` in `syncache.py`, then `test --extended -j 4 --only syntax` |
| other `tooling/` runner / server code (`runner.py`, `servers.py`, `sqlite_worker.py`) | full run: `test --extended -j 4 --no-cache` |
| `build.py`, `schemas/` | full run: `test --extended -j 4` (server answers do not change: the cache stays valid) |

Several `--only` options combine: `--only syntax:dml.update --only probe:dml.returning`.

## License

MIT, see [LICENSE](LICENSE). This covers the specs, the bundle built from them and the tooling. Links to vendor
documentation in `sources` point to material under its own terms; none of it is copied here.
