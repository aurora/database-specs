# Bundle format changelog

`dist/db-specs.json` is the interface to consumers (runtime libraries such as libdbspec, generated code in client
projects). Its top-level `format_version` is `FORMAT_VERSION` in `tooling/dbspecs/build.py`. This file records every
change to what the bundle can express, so a consumer can see what it has to implement when it moves to a newer
database-specs commit.

Content changes (new engines, versions, capabilities, queries, operations, keyword lists, corrected ranges) are data
and do not belong here.

## What counts as a format change

- **Breaking - bump `FORMAT_VERSION`:** a consumer that does not know the change would give a *wrong* answer if it
  ignored it. Examples: a new value in an existing enum (a `when.effect`, a string `escape` kind, a comment `kind`, a
  capability status), a new `transform` kind, new template syntax beyond `{{param}}` / `{{#param}}...{{/param}}`, a
  changed meaning of an existing field (range rules, placeholder style), a removed or renamed field.
- **Additive - no bump, but an entry here:** a new optional field or section that a consumer can ignore and still
  answer everything it answered before correctly (it only misses the new information). Examples: a new top-level
  section, a new informational field such as `notes` or `sources`.

When in doubt, treat it as breaking.

## Entries

Newest first. Each entry: date, `format_version` after the change, breaking or additive, what changed (the schema
files and fields involved), and what a consumer has to do.

### 2027-01-01 - format_version 16 (breaking): name roles in the grammars

- EBNF: a name built-in or a rule reference can have a role, `label:table`, `name:new-alias` (README, "Name roles", with the
  list of roles). New lexical form of a name in the grammars: `[A-Za-z_][A-Za-z0-9_]*(:[a-z][a-z-]*)?`. The grammars of `dml.*` and
  `query.*` use it. Some of their rules are divided into more alternatives than before; they match the same statements.
- Expected tokens ("Syntax diagnostics") name the role: `identifier:column` instead of `identifier`.
- `dist/fixtures.json`: the cases of `completion` can expect `names` (null: no answer from the grammar), `words` and `not_words`; their `setup` and
  `cleanup` can contain `{sql, since, until}`.
- New in README: "From the grammar" (completion level 2), with the steps of the algorithm, when the answer is null, and what goes before it
  (`signature.params`).
- Consumer: read the role. One that only matches can drop everything from the `:` on. To report expected tokens as the fixtures
  have them, a role on a rule has to reach the names inside it. Ignore the three new expectations until level 2 is implemented.
- Why, decisions, tests and known limits: `docs/handover/2027-01-01-format-16-name-roles.md`.

### 2026-12-31 - format_version 15 (additive): syntax diagnostics

- `syntax.*.grammars.*.coverage`: a strict gap makes a grammar `incomplete` only when its example has `expect: valid` (a
  `semantic-error` is rejected by the server as well). Same values and meaning ("a rejection is a sure error"), but 18 MariaDB
  grammars and others now say `partial` or `complete`.
- `lexical.*.other_grammar`: session settings (`{setting, value, effect}`, as in `when`) under which the grammars do not describe
  the server's parser (MariaDB `sql_mode=ORACLE`).
- README "Syntax diagnostics" describes how a matcher finds the failing token, the expected tokens and the status from the grammars,
  the coverage, the reserved words and the statement classes, for one statement and for a unit as a client sends it. `dist/fixtures.json`
  has the new section `diagnostics`; its cases without `syntax` are units.
- Consumer: nothing to do; to report syntax errors, implement that section and check it with the fixtures.
- Why, decisions and known limits: `docs/handover/2026-12-31-syntax-diagnostics.md`.

### 2026-12-31 - format_version 15 (breaking): completion of procedures and of names in strings

- `context.*.completion.clauses[].slot` has the new value `procedure`, with the new field `arguments` (T-SQL EXEC); `unless_after`
  can name punctuation (`","`), and the new `only_after` limits an opener to the start of a statement (CALL). New `completion.strings`: `[{after, slot: time-zone | use-hint, list?}]`.
- The answer has the new slots `procedure`, `argument`, `time-zone` and `use-hint`, and `signature` the fields `kind`, `schema`,
  `database` and `argument_name`, `qualifier` the field `database`; the corpus writes such a signature as
  `procedure schema.name#1` or `#@name` and has the new expectation `parameters`.
- Consumer: implement README "Completion" (`strings`, "The procedure clause"), or skip clauses with the slot `procedure`; positions after EXEC
  and CALL then stay `unknown` as before.
- Why, decisions, tests and known limits: `docs/handover/2026-12-31-format-15-completion-of-procedures.md`.

### 2026-12-31 - format_version 14 (additive): system objects

- New top-level section `objects` (README, "System objects"): per engine `{complete, notes, versions, objects, names?}`; each object
  `{schema?, name, kind, versions, parameters?, returns?, docs?, internal?, build_dependent?}` with `kind` table, view, table-function,
  function or procedure; a parameter is
  `{name, type?, mode?, optional?, versions?}`, with `versions` only where they differ from the object's. `parameters: []` = takes
  none; missing on a routine that is not internal = unknown. `names` (SQL Server):
  `time-zones` and `use-hints`, each a list of `{name, versions?}`. About 0.7 MB. Columns are not
  in it: read them with `introspection.list-columns`, which now lists those of SQL Server's system objects too.
- Consumer: a name that is not listed is a hint, never an error. Candidates for `relation` and `table` slots and for procedures after EXEC / CALL. It can be ignored.

### 2026-12-31 - format_version 14 (additive): whitespace, line breaks and continued strings per dialect

- Lexical `whitespace` (`schemas/lexical.schema.json`, new, optional): a regex for one whitespace character that replaces the
  Unicode `White_Space` characters. All dialects but SQL Server: there a no-break space or U+2003 belongs to a word.
- Lexical `line_breaks` (new, optional; PostgreSQL, SQL Server): the characters that end a line comment and count as the line
  break between continued literals. Missing: the line feed.
- `strings[].continuation_comments` (new, optional; PostgreSQL): `'a' -- c` and `'b'` on the next line are one literal.
- Consumer: apply them in the lexer (README, "Lexing", steps 3, 6 and 7). One that ignores them behaves as before: it accepts
  a no-break space the server rejects, and misreads the rare statements with a lone carriage return after `--` or a comment
  between continued literals.
- Completion: the name of a quoted identifier is its content with doubled quotes resolved, without its prefix
  (`U&"dat"` is `dat`).

### 2026-12-30 - format_version 14 (additive): names with an escape character of their own

- `identifiers.quotes[].escape_clause` (`{keyword, string_kinds, character, notes}`, `schemas/lexical.schema.json`, new,
  optional; PostgreSQL): `U&"d!0061t" UESCAPE '!'` is one identifier token (README, "Lexing", step 7).
- Consumer: extend the token of the quoted identifier. One that ignores the field reads `UESCAPE` and the string as tokens
  of their own, and the grammars reject such names (the option lists of EXPLAIN and VACUUM too, which took
  them before). The string after the keyword need not be decoded: one with a backslash escape is accepted unchecked. The value of the token is what stands between the
  quotes; its escapes are not decoded.

### 2026-12-30 - format_version 14 (additive): the word pattern of older servers

- `identifiers.older_word_patterns[]` (`{until, pattern, notes}`, `schemas/lexical.schema.json`, new, optional): replaces
  `identifiers.word_pattern` on a server older than `until` (the first entry that applies). Used by Manticore: up to 29.2 a
  character outside ASCII and outside a string cuts the statement there, and the server runs the part before it
  (`TRUNCATE TABLE t_2ø` empties `t_2`).
- `variables[]` entries may have `since` / `until`, as the other lists of the lexical spec have.
- Consumer: choose the pattern by server version. One that ignores the fields reads such names as before (as names on every
  version), so nothing breaks, but it cannot warn about those statements.
- `errors.<engine>.location` of Manticore and Sphinx has a new rule `cut-at-non-ascii` (existing kind `near-text`).

### 2026-12-30 - format_version 14 (additive): a mismatch can be a warning

- `grammars.<engine>.severity` (`schemas/syntax.schema.json`, new, optional): `error` (default) or `warning`. With
  `warning` the server runs the statement, ignores the text (at least from the mismatch on) and reports a warning. Used by the new
  spec `query.optimizer-hints` (MySQL 5.7+, MariaDB 12.0+; Manticore reports errors), which the lexical specs name in
  `embedded_languages` for the content of a comment of kind `hint`.
- Consumer: to check hints, tokenize the content between `/*+` and `*/` with the entry's `lexical` and `word_pattern`
  and show a rejection as a warning, never as an error of the statement. A consumer that does not check embedded
  languages has nothing to do.
- `embedded_languages[].within` (`schemas/lexical.schema.json`, new, optional): `string` (default) or `comment`. The hint
  entries are the first ones that are not string literals.
- Additive under one assumption: a consumer picks embedded languages by their context. One that checks the content of every
  `embedded_languages` entry generically must read `within` and `severity` first, else it reports hints that MySQL and
  MariaDB only warn about as errors.

### 2026-12-29 - format_version 14 (additive): a used grammar may start later

- `grammars.<engine>.uses` (`schemas/syntax.schema.json`) may name a spec whose `since` is later than the using entry's.
  Every reference that reaches a rule of the later grammar is annotated (`/* @since 15 */`); `validate` checks it, also
  for rules that a later grammar overrides, so the filtered grammar of an older version never gets there. No grammar
  needs it at present.
- Consumer: nothing to do when the merge follows the entry of 2026-12-24: merge all rules whatever the used entry's
  `since` says, then filter by version. A consumer that skips a used grammar because of its `since` must not leave a
  reference undefined in the versions it covers.

### 2026-12-29 - format_version 14 (breaking): connecting

- Protocol `connection` (`schemas/protocol.schema.json`, new): `tls` (how it starts, the modes a client can offer,
  `direct_alpn`, `client_certificate`) and `parameters` (what a client can send while it connects, with neutral ids, the
  field that carries it, `wire_values` and `max_length`).
- Protocol `authentication` (in the schema before, used by no file): now filled for `mysql`, `postgresql` and `tds`,
  with a new required `secret`: `challenge`, `weak-challenge`, `cleartext`, `cleartext-or-rsa`, `token` or `none`.
- Engine `protocols[].connection` (`schemas/engine.schema.json`, new): `default_authentication`, `tls_offered`,
  `direct_tls`, `tls_query`, `parameters` (`effect`, `example`, `verify`, `rejects`) and `refusals` (`case`, `code`,
  `when`), all versioned, the last match wins, no entry means unknown.
- Breaking because `protocols[].handshake.auth_plugins` and `handshake.tls` (free text, Manticore and Sphinx only) are
  removed. Consumers: read `default_authentication` and `tls_offered`. Everything else is new and can be ignored.
- Error classes (content): 1130, 1820, 1862, 3118 (MariaDB 4151), 3159 and SQL Server 18470, 18486 - 18488 are `authentication`,
  1226 is `out-of-resources`, 4060 is `unknown-object`; before, they were `other`.
- Meaning and the rules for a client: README, "Connecting"; decisions: `docs/design/2026-12-29-connection-parameters.md`.

### 2026-12-29 - format_version 13 (breaking): a number ends before a stop text

- Lexical `number_stop` (`schemas/lexical.schema.json`, breaking): a number token ends before this text, also where the
  text starts inside the match of the number pattern. PostgreSQL has `..`: `1..10` is the number `1`, the operator `..`
  (new in `operators`) and the number `10`; before, it was `1.` and `.10`.
- Breaking because the bounds of a PL/pgSQL loop (`FOR i IN 1..10 LOOP`, new syntax spec `procedural.plpgsql`) do not
  match its grammar with the old tokens. SQL itself has no valid statement with `..`.
  Consumers: README, "Lexing and splitting", step 9.

### 2026-12-28 - format_version 12 (breaking): extra white space, comments that may stay open

- Lexical `extra_whitespace` (`schemas/lexical.schema.json`, breaking): a regex for one character that is whitespace for
  this dialect besides the Unicode `White_Space` characters. SQL Server has U+0001 - U+0008, U+000E - U+001F and U+200B.
  Breaking because without it `a<U+200B>FROM` has no valid tokens. Consumers: README, "Lexing and splitting", step 3.
- Lexical `comments[].may_stay_open` (breaking): a block comment without its close is accepted by the server: `always`
  (Manticore, Sphinx) or `with-content`, only if a character follows `open` (SQLite). Every other unterminated comment now makes a statement invalid in
  the check against a grammar, like an unterminated string; before, such comments were dropped. Consumers: reject them in
  the syntax check unless the rule allows it. The tokens of the lexer do not change.
- Why, decisions, tests and known limits: `docs/handover/2026-12-28-format-12-sqlserver-white-space-and-open-comments.md`.

### 2026-12-28 - format_version 11 (breaking): a parameter is its sign and one more token in grammars

- Grammar tokens: a `parameter` token of the lexer is spelled out as exactly two tokens, its first character (the sign:
  `?` `:` `@` `$`) and the rest: a number when the rest is ASCII digits only, else one word, whatever characters it holds;
  a sign alone is one token. Before, all leading characters outside `[A-Za-z0-9_]` were split off one by one.
- Breaking because the SQLite parameters now include `$::a`, `$a::b(x.y)` and `:$a`, and names that start with a
  letter outside ASCII (`:über`): with the old split a consumer's syntax check rejects these valid statements.
  Consumers: `:über` is `:` and the word `über`, `$::a` is `$` and the word `::a`, `$1` stays `$` and the integer 1.

### 2026-12-27 - format_version 10 (breaking): executable comments with excluded versions, names after a qualifier, hosts

- Lexical `comments[]` of kind `executable` (`schemas/lexical.schema.json`): `version_excluded: { since, until }`, a
  range of version numbers (since inclusive, until exclusive) whose comments are plain comments on every server.
  MariaDB's `/*!` has `5.7` to `10`: it skips `/*!50700` to `/*!99999`; its `/*M!` has no range.
- Breaking because a consumer that ignores it reads skipped content as SQL (tokens, classes, statement units).
  Consumers: the content is SQL when the version is not above the server's and not in this range.
- Lexical `identifiers.digit_names_after` (breaking, a character): directly after a word token and directly before a
  character of a word it is a token of its own and the next token is a word, also where a number matches. MySQL and
  MariaDB have `.`: `t.1b`, `t.1` and `t.1e5` are three tokens each. Consumers: README, "Lexing and splitting", step 9.
- Context rules `highlight.hosts` (breaking, boolean): a variable directly after a name is the host of an account name
  (`user@localhost`): it and a word before it have the class `identifier`. Consumers: README, "Highlighting", step 3 of the context rules.
- Context rules `highlight.parameter_lists` (additive, sequences): like `column_lists`, but the name before `(` is
  optional and keeps its class (routine parameters, `JSON_TABLE(... COLUMNS (`). Consumers: README, step 1.
- Context rules `highlight.operand_names` (additive, `{ in, before, after, unless_after, not }`): a non-reserved word
  between two tokens that leave only an operand there is a name (`SELECT id, name FROM t`): `identifier`. New placeholders
  `$operator` and `$end`, only in this rule. Consumers: README, step 5 of the context rules.
- Splitter option `whole_executable_comments`, off by default (additive; behaviour of the reference, nothing in the
  bundle): no terminator inside an open executable comment ends a unit. Consumers: README, "Splitting".
- `dist/fixtures.json`: split cases have `options` (`schemas/split.schema.json`), the options to call the splitter with;
  empty means the defaults. Consumers: pass them, otherwise the cases with an option fail.
- Why, decisions, tests and known limits: `docs/handover/2026-12-28-format-10-querymole-findings.md`.

### 2026-12-27 - format_version 9 (additive): grammar coverage

- Syntax grammars (`syntax.<id>.grammars.<engine>.coverage`, generated by `build`): `[{since, until, level, loose?}]`
  with `level` `complete` | `partial` | `incomplete` and `loose` the rules through which a partial grammar accepts
  anything (README, "Grammar coverage").
- The ranges end after the newest tested version; a version outside every range has no claim (level `unknown`,
  treat it as `incomplete`).
- Consumer: report a grammar rejection as an error only where the level is `complete`, or `partial` on a path that
  does not go through a `loose` rule; elsewhere answer "unknown". A consumer that ignores the field reports errors as
  before (no answer of it changes), so this is no bump; but it is the field that tells where an error is sure.

### 2026-12-26 - format_version 9 (breaking): known grammar gaps on syntax examples

- Syntax examples (`schemas/syntax.schema.json`, `examples[].gap`, enum `strict` / `loose`): the grammar knowingly
  deviates from the server for this example. `strict`: the grammar rejects a statement the server parses (`expect`
  is `valid` or `semantic-error`); `loose`: the grammar accepts a statement the server rejects as a syntax error
  (`expect` is `invalid`). `expect` still describes the server.
- Verification results of kind `syntax` may have the outcome `gap` (the server agreed with `expect`, the grammar
  deviated as declared).
- Breaking because a consumer that runs the examples against its own grammar matcher would otherwise count the gap
  examples as mismatches. Consumers: expect the inverted grammar answer for examples with `gap`; a strict gap for a
  statement class / engine / version is a reason to report a grammar rejection there with lower severity.
- `gap` belongs to one example and so to that example's engine / version ranges (`engines`): a consumer that lowers
  the severity for a statement class, engine and version with strict gaps evaluates those ranges.
- `semantic-error` vs `invalid` is checked on the servers since 2026-12-27: a `semantic-error` example got an error
  outside the engine's `syntax` class (`errors.classes`), a loose gap a syntax-class error. Before, any rejection
  satisfied both. For Manticore / Sphinx (every error is 1064) only the class's message patterns tell them apart.

### 2026-12-26 - format_version 8 (additive): `cached` on syntax verification results

- `verification.results[]` of kind `syntax` may carry `cached: true`: the server's answer was reused from the
  syntax result cache (README, "Syntax result cache") instead of being sent again in that run. It was observed on
  the same server image within the last 7 days; the outcome means the same. Consumers can ignore the field.

### 2026-12-24 - format_version 8 (breaking): grammars that use other grammars, built-ins `label` / `operator` / `plain_identifier`, PostgreSQL operator tokens

- Syntax grammar entries (`schemas/syntax.schema.json`, `grammars.<engine>.uses`, array of syntax ids): the rules of
  those specs' grammars for the same engine (recursively) are part of this grammar, as if written in its `ebnf`.
  `grammars.<engine>.overrides` (array of rule names, only with `uses`): rules this grammar defines although a used
  grammar has them; its definition replaces the used one everywhere, also where the used grammar's own rules refer to
  it. Any other rule defined in both is identical. First used by `dml.select` (PostgreSQL), which uses
  `query.expressions` and overrides its hooks `query` and `subquery`. Exact merge, as the tooling does it:
  - merge bottom-up: a used grammar is first merged with its own `uses` (its `overrides` applied), then its rules are
    added; rules that two used grammars both define are identical (`validate` guarantees it), so the order of `uses`
    does not matter and no conflict detection is needed;
  - the merged grammar is one grammar: the keywords that `identifier`, `word` and `unreserved_identifier` exclude are
    the keywords of all merged rules (all versions), so a used grammar can make a word a keyword in the using one;
  - imported rules are filtered by the same version as the own rules (their `@since` / `@until`); the used entry's
    `since` restricts nothing (a later one is possible since the entry of 2026-12-29);
  - imported rules are tokenized and matched with the using entry's settings; `validate` requires the used entries
    to have the same `lexical`, `word_pattern` and `case_sensitive_keywords`.
- A grammar defines no rule with the name of a built-in (`validate`), so a reference to a built-in name is always the
  built-in. Rules that had such names were renamed (MySQL / MariaDB / SQL Server `label` -> `block_label`,
  `expression` -> `loose_expr`; Manticore / Sphinx `word` -> `plain_word`; PostgreSQL `operator` ->
  `exclusion_operator` / removed).
- New built-in terminals: `label` (one word token, keywords and reserved words included, or one quoted identifier);
  `operator` (one operator token of the dialect's lexer, see below); `plain_identifier` (a word that is no keyword of
  the engine at all - the reserved and non-reserved lists of a complete generated keyword list - or a quoted
  identifier; without a complete list it behaves as `unreserved_identifier`).
- Lexical specs (`schemas/lexical.schema.json`, `generic_operators`: `chars`, `strip_trailing`, `keep_trailing_with`):
  a run of `chars` is one operator token, the longest one, cut where a comment opener starts, then without trailing
  `strip_trailing` characters (never below one) unless the run contains a character of `keep_trailing_with`; an entry
  of `operators` wins when it is longer. A single character of `chars` is an operator token too. PostgreSQL has it
  (`a = = 1` is two tokens, `@-@` one). Grammars write such runs as one literal (`'-|-'`) or match them with
  `operator`.
- Grammar tokens: a parameter (`parameters` of the lexical spec) is spelled out as its leading punctuation and the
  rest (`$1` is `'$'` and the integer `1`; the lexer decides where it ends, so `$1.f` is `$ 1 . f`).
- `grammars.<engine>.wrap` contains exactly one placeholder: `{{sql}}` (the example text as it is) or `{{literal}}`
  (the example as a string literal). Only the test runner uses `wrap`.
- New fragment spec `query.expressions` (start rule `expr`, not a statement): `statements.<engine>.syntax_parts`
  names it.
- Consumer: before matching, merge the rules of every grammar in `uses` (same engine) as above, keeping its own
  definition for the names in `overrides`; implement `label`, `operator`, `plain_identifier` and the
  `generic_operators` rule of the lexer. A consumer that ignores `uses` finds undefined rules (`expr`) in
  `dml.select` and cannot match it, hence the bump.

### 2026-12-23 - format_version 7 (breaking): case-sensitive grammar keywords

- Syntax grammar entries (`schemas/syntax.schema.json`, `grammars.<engine>.case_sensitive_keywords`, boolean, default
  false): when true, a keyword literal of the grammar (`'AND'`, `'relaxed'`) matches a word token only in exactly
  that spelling, and the built-ins `identifier`, `unreserved_identifier` and `word` exclude only those exact
  spellings (a lower-case `and` is an ordinary word). Without the flag both compare ignoring case, as before. First
  used by the embedded full-text languages `fulltext.sqlite-fts5-query` and `fulltext.manticore-query`.
- Consumer: keep the literal's spelling and compare exactly when the flag is set. A consumer that ignores it reads
  `and` alone as an operator in FTS5 (the server: a term) and accepts `near(a b)` (the server: an error), hence the
  bump.

### 2026-12-21 - format_version 6 (breaking): pivot transform

- Query variants (`schemas/query.schema.json`, `variants[].pivot: {name, value}`, only with `transform`): the SQL
  returns name / value rows. Fold them into one raw row (the `name` column's value is the column name, the `value`
  column's value its value) before running the transform; names are compared exactly (case included) and values are
  not interpreted; a name the engine does not report reads as NULL for the rules and `extra_columns` (a `map` rule on
  it is an error); no raw rows give no row; a name twice or a NULL name is an error. First used by
  `introspection.table-statistics` (Manticore SHOW TABLE ... STATUS, Sphinx SHOW INDEX ... STATUS).
- Transform `column` rules (`transformRule`): new option `null_if` (text): a raw value equal to it is NULL, applied
  before `map` / `equals` / `contains` / `empty_as_null` (Sphinx 3 reports `disk_bytes = -1` for pq indexes).
- Consumer: implement the fold (README, "Queries and templates", "Pivot") and `null_if`. A consumer that ignores `pivot` would map
  every name / value row to its own result row and fail on the missing columns, hence the bump.

### 2026-12-20 - format_version 5 (additive): statement classification

- New top-level section `statements.<engine>` (`schemas/statements.schema.json`): `prefix` (what is skipped before the
  main statement: `parenthesis`, `with`, `after_with`) and `rules`, each with `class` (the syntax spec id where one
  exists), `match` (word sequences at the main statement's start; an element is a word, a list of alternatives or
  `"*"`: up to 12 tokens, no opening parenthesis), `contains` / `not_contains` (words at parenthesis depth 0),
  version range and the facts `rows` (yes / no / depends), `writes` (no / data / schema / depends), `transaction`
  (transactional / non-transactional / implicit-commit / not-allowed / control / depends) and `changes`
  (current-schema / settings / transaction). The first rule in range that matches wins; no rule: unknown statement.
  Words are unquoted word tokens of the reference lexer compared in upper case (a system variable counts by its name);
  punctuation and operators compare by their text; `"<name>"` fits any word or quoted identifier, `"<variable>"` a
  user / local variable. The gap takes the first fit of the next element (no backtracking), crosses an empty `()`,
  and stops at any other `(`, a terminator and the words AS / CREATE. `contains` looks at the statement's parenthesis
  level (for a leading parenthesized query, the level after its closing parenthesis), up to the first terminator
  outside parentheses. `prefix.set_statement` (MariaDB) skips `SET STATEMENT ... FOR`. `batch` (SQL Server) splits a
  unit into statements at terminators outside blocks (`blocks`, `continues`, `rest_of_batch`; README, "Statement
  classification"). New match features or fact values later are breaking.
- `dist/fixtures.json` has `statements`: per case the statement, the expected class and rule (and for a batch the
  class and rule of each statement, `statements`), and the version range. The facts are the rule's: look the rule up
  in the bundle.

### 2026-12-20 - format_version 5 (breaking): error codes per meaning, severity in classes

- `error_codes.<engine>.codes[]` has one entry per code and set of fields: a code the engine renamed or reassigned
  between versions (MySQL 4168, the MASTER / SLAVE renames, MariaDB 11.7's 4196-4203) appears once per meaning, each
  with its own `versions`. A consumer that takes the first entry of a code gives the wrong name; look a code up
  together with the version. Version rule: resolve the server version to a listed version (`versions`, the rule of
  the keyword lists), then pick the entry whose ranges contain that listed version.
- Class rules may have `min_severity` (SQL Server) instead of codes: the rule matches an error whose severity (the
  ERROR token's, else the list's default) is at least that. A rule with a `pattern` does not match without a message.
- `class: other` is no longer allowed in a rule (it is the answer when no rule matches).
- `dist/fixtures.json` `error_classes[].scenarios[].sent[]` carries `fields` (SQL Server `severity`).

### 2026-12-20 - format_version 4 (additive): error catalogue and classes

- New top-level section `error_codes.<engine>` (`schemas/errorlist.schema.json`, generated): every error code of the
  listed versions with `name`, `sqlstate` (MySQL / MariaDB), `severity` (SQL Server), `kind` (`client`: a code of the
  client library, not sent by the server; `warning` / `success`: not an error) and `versions` (ranges as in
  `functions`); `sqlstate_classes` (PostgreSQL class titles), `method`, `complete`, `notes`. Look a version up by the
  rule of the keyword lists.
- `errors.<engine>.classes` (`schemas/errors.schema.json`): rules that give an error a `class` (`connection-lost`,
  `deadlock`, `serialization`, `lock-timeout`, `timeout`, `canceled`, `duplicate-key`, `foreign-key`, `not-null`,
  `check`, `invalid-data`, `permission`, `authentication`, `syntax`, `unknown-object`, `already-exists`, `read-only`,
  `out-of-resources`; no rule: `other`) and `retry` (`statement` / `transaction`). A rule matches by `codes`,
  `code_prefixes` (SQLSTATE classes), `extended` (SQLite: code & 255 in `codes`) and an optional message `pattern`;
  the first matching rule in range wins. A new class or a new match field later is breaking. Consumers that ignore
  the section classify every error as `other`, as before.
- `dist/fixtures.json` has `error_classes`: per scenario the class, codes and retry, and in `sent` the error each tested
  target sent (code, message).

### 2026-12-20 - format_version 4 (additive): server error locations

- New top-level section `errors.<engine>` (`schemas/errors.schema.json`): `location` rules that turn an error the server
  sent (code, message, PostgreSQL `position`, SQL Server `line`) into a range of the statement (README, "Server errors").
  Rule `kind`s: `near-text`, `near-token`, `position`, `end`, `unterminated`, `none`; rule fields `codes`, `pattern`,
  `line` (`group` / `field`), `lines_from`, `trailing`, `cut_after_bytes`, `ellipsis` (near-text), `name` (`exact` /
  `suffix`, near-token) and `hint`. A new kind or a new field that changes a match later is breaking.
  Consumers that ignore the section answer "location unknown", as before. A range from a `hint` rule is a name match,
  not a position the server sent; report it as such.
- `dist/fixtures.json` has `errors`: per case the statement, the expected range (UTF-8 bytes) and rule, and in `sent` the
  error each tested target sent (code, message, fields), to replay the rules offline.

### 2026-12-20 - format_version 4 (breaking): function constructs

- Entries with `construct: true` in `functions.<engine>.functions[]` (added in format 3 as additive) are grammar, not
  functions: a consumer that treats them as ordinary functions offers `CURRENT_DATE(` or `AGAINST(` where the engine
  takes no parentheses or only a fixed syntax. Consumers must read `construct` and the forms' `parens` (`none`: no
  parentheses; `optional`) before offering a call; hence the bump.
- A name may appear twice in one engine's list, as a construct and as a listed function, with disjoint `versions`
  (PostgreSQL `EXTRACT` until 14, `extract` since 14): look a name up together with the version.
- Forms carry their `notes`; the curated `example` and `probes` (statements the tests run) stay in the specs.

### 2026-12-17 - format_version 3 (additive): function forms and constructs

- `functions.<engine>.functions[]`: `forms` (README "Functions", "Forms"): `{text, parens: required | none | optional,
  parts, versions?}` with parts `{keyword}`, `{punct}`, `{param, slot, values?}`, `{optional}`, `{choice}`,
  `{group}`, `{repeat}`; slots expression / type / keyword / name / list / unknown (a new value later is breaking).
  New entries with `construct: true` (grammar such as PostgreSQL `CAST`, `COALESCE`, `CURRENT_DATE`): `kinds`,
  `versions` (`[{}]` = every version), `docs`, `forms`, no `signatures`. A consumer that ignores them misses
  candidates and parameter names but answers nothing wrong.
- The completion answer: `signature.params` (`[{name, slot, values?}]`), and inside a call with forms the slots follow
  them (README "Completion"). Corpus signatures may end in `:param|param`.

### 2026-12-17 - format_version 3 (additive): completion after the audit

- `context.<dialect>.completion`: clauses get `alias` (false: no alias after the relation), `unless_after` and `in`
  (statement starts), `open` sequences may use `$name` / `$number`; new keys `skip`, `stop`, `set_operators` and
  `lateral` (README "Completion"). A consumer ignoring them answers wrong slots (INTO in SELECT, LIMIT, DISTINCT), so
  implement them with the rest of the section; nothing was published in between, the version stays 3.
- The answer: `slots` may be empty (nothing to complete), `ctes` lists the statement's CTEs, a relation may have
  `kind: function`, `signature.argument` may be null, `replace` offsets are UTF-8 bytes in `show complete --json`.
- `dist/fixtures.json` completion cases: `cursor` (another marker), `reject` (texts the server must reject),
  `expect.ctes`, `?` in `expect.signature`.

### 2026-12-17 - format_version 3 (additive): completion

- `context.<dialect>.completion` (`schemas/context.schema.json`): `alias`, `clauses` (`{open, slot, list?}`, slot one
  of relation / expression / column / new-name; a new value later is breaking) and `not_alias`, applied as README
  "Completion" says. The answer's slot list (keyword, function, type, schema, table, column, relation, new-name,
  new-alias, unknown) is part of the format.
- `dist/fixtures.json`: a new section `completion`, a list of `{id, description, engines, versions, cases}` with each
  case `{sql (cursor as |), expect: {slots?, qualifier?, qualifier_relation?, relations?, replace?, signature?}, complete?,
  engines?}`.

### 2026-12-16 - format_version 3 (additive): functions

- New top-level section `functions` (README, "Functions"): per engine `{complete, versions, functions}`; each function
  has `name`, `kinds` (fixed list: scalar, aggregate, window, table, procedure; a new value later is breaking),
  `versions` (ranges), optional `docs`, `internal`, `description`, `notes` (kinds, docs and internal are those of the
  newest version that has the function), and `signatures` (none for internal functions): each either
  `{params: [{name?, type, optional?, variadic?, within_group?}], returns?}`, `{arity}` (exactly) or `{min_arity}` (at
  least), with `versions` only where they differ from the function's. An empty list: a call with its own syntax
  (CAST(x AS t)), confirmed on the server.
- Context rules (README, "Context rules"): the call rule also makes a reserved word a `function` when the version's
  function list has it (`left(`), except after an operand, before THEN / DO and in `no_calls_in` statements (a new
  rule key). `dist/fixtures.json` `highlight` expects these classes: a consumer has to implement them to pass.
- `dist/db-specs.json` is written without indentation (whitespace only).

### 2026-12-16 - format_version 3 (additive): context rules

- New top-level section `context`: per dialect (lexical id) the rules of `context/<dialect>.yaml`
  (`schemas/context.schema.json`): `highlight` with `qualifier`, `qualifier_reserved`, `call`, `name_lists`,
  `names_after` (a sequence or `{after, unless_after, calls}`), `name_skip`, `not_names`, `type_after` (`{after, in,
  usage}`), `types_in_calls`, `column_lists`, `definition_after`, `not_columns`, applied as README "Highlighting",
  "Context rules" says. The rule kinds and their order are part of the format: a new kind later is breaking. A consumer
  that ignores the section classifies as before (without `type` / `function`).
- `dist/fixtures.json` `highlight`: the expected classes include the context rules, so a consumer has to implement
  them to pass these fixtures.

### 2026-12-16 - format_version 3 (additive): data types

- New top-level section `types` (README, "Data types"): per engine `{complete, versions, types}`. Each type has `name`,
  `category` (fixed list in `schemas/types.schema.json`; a new value later is breaking), optional `params`
  (`{name, kind, required?, brackets?}`, kinds length / precision / scale / fsp / values / dimensions) and
  `params_after_word`, `docs`, optional `description`, `internal`, `notes`, and `spellings`:
  `{name, column, cast?, strict?, reported}`. `column`, `cast` (only for engines with CAST) and `strict` (SQLite) are
  lists of ranges `{since?, until?}`, an empty list meaning never on a tested version; `reported` is a list of
  `{value, versions: [ranges]}` (MySQL GEOMETRYCOLLECTION is geometrycollection before 8.0, geomcollection since).
  Versions older than the first of `versions` are unknown. A consumer that ignores the section answers as before.

### 2026-12-16 - format_version 3 (additive): token classes

- README, "Highlighting": a fixed list of token classes (`keyword.reserved`, `keyword.nonreserved`, `type`, `function`,
  `identifier`, `identifier.quoted`, `string`, `number`, `comment.line`, `comment.block`, `comment.hint`,
  `comment.executable`, `operator`, `punctuation`, `parameter`, `variable`, `client-command`, `unterminated`,
  `unknown`; `schemas/highlight.schema.json`) and the rule that maps a lexer token onto one, using the keyword lists
  already in the bundle. Nothing in `db-specs.json` changed.
- `dist/fixtures.json`: a new section `highlight`, a list of `{id, description, engines, versions, settings, script,
  tokens}` with `tokens` a list of `{text, class}` or `{text, class, by_version: [{engine?, since?, until?, class}]}`
  (the last matching entry wins); whitespace is not listed. A consumer can ignore it.

### 2026-12-15 - format_version 3 (additive): setting changes

- `lexical.*.setting_changes` (`schemas/lexical.schema.json`): per setting a `when` reads, a `read` query and the
  `forms` of statements that change it for the session (kinds `assignment-list`, `set`, `reset`, `statement`, `call`,
  `option-list`; README, "Lexing and splitting", "Setting changes"). The reference splitter marks such units with
  `changes_setting` (`show split --json`); a client runs the unit, reads the value back and lexes the rest of the
  script with it. A consumer that ignores the field splits as before, with the settings it started with.
- `dist/fixtures.json`: split units may carry `changes_setting`; the units after it assume the value the server
  reported, so a consumer replays them with the setting from the case's next units (or runs them on a server).

### 2026-12-15 - format_version 3 (additive)

- `lexical.*.statements.client_commands` (`schemas/lexical.schema.json`): commands of the vendors' command-line clients
  (mysql, mariadb, psql, sqlcmd, sqlite3) with `forms`, `position`, `reach` and `effect` (README, "Lexing and
  splitting", "Client commands"). The reference lexer emits them as tokens of kind `client-command`, the splitter as
  units of kind `client-command` (`show split --json`), which a client never sends. A consumer that ignores the field
  splits exactly as before (and sends such a command to the server, which rejects it).
- `dist/fixtures.json`: split units may have `kind: client-command`.

### 2026-12-14 - format_version 3 (additive)

- The splitter marks the **unfinished tail**: the last unit is `complete: false` (in `show split --json`) when the
  script ends inside an open block or an unterminated string, quoted identifier or comment (README, "Lexing and
  splitting"). A consumer that ignores it splits exactly as before and only misses the flag.
- **`dist/fixtures.json`**, a new artefact written by `dbspecs build` next to the bundle, with the same
  `format_version`: `split` lists the cases of `tests/split/` (id, engines, version ranges, the session settings the
  splitter gets, the script and the expected units as `{text, repeat?, complete}`), each checked on the servers. A
  consumer can use it as conformance fixtures for its splitter; the bundle itself is unchanged.

### 2026-12-11 - format_version 3 (breaking)

The lexical specs (`schemas/lexical.schema.json`) carry what a lexer and statement splitter need as data; README,
"Lexing and splitting" defines how a consumer applies them (reference: `dbspecs show tokens` / `show split`).

- New required `numbers` (versioned number literal patterns with a kind) and `identifiers.word_pattern` (what one
  unquoted word is, separate from `unquoted_pattern`). Longest match among numbers, variables, parameters and words;
  a number wins a tie.
- `operators` now lists every operator of two or more characters the lexer keeps together; single characters and
  operator words left it (`operator_words` holds DIV, MOD, ...).
- Quotes: `tag` (dollar quoting is `open: "$"`, `close: "$"` and a tag pattern, no longer `$tag$`), `prefix_pattern`
  (character set introducers, no longer `prefix: "_"`); `escape` items may be objects with `when`
  (`NO_BACKSLASH_ESCAPES`, `standard_conforming_strings`).
- Comments: `open` is the exact opening text (`--` with `requires_trailing_whitespace`, no longer `"-- "`);
  `version_digits` for executable comments; MariaDB `/*+` is a block comment until 12 and a hint since.
- `when` requires `value` and `effect`; values are text and matched as a comma-separated list.
- `statements.batch_separator` is an object (`keyword`, `case_insensitive`, `count`); `client_delimiter_command`
  has defined semantics; `body_quoting` is replaced by `blocks` (begin / end word sequences, `within`,
  `at_statement_start`, `nested_only`), `statement_start_after` and `labels`.
- `escape_outside_quotes` for the full-text query language.

A consumer has to implement README, "Lexing and splitting"; reading format 2 lexical fields as before gives wrong
tokens (comment openers, prefixes, dollar quotes).

### 2026-12-11 - format_version 2 (additive)

- `verification` results of kind `ident` with id `<protocol>.detection` carry a new field `texts`:
  `[{query, text}]`, one entry per distinct detection query of that protocol in detection order, with what the
  server answered (`query` null = the handshake's version text, `text` null = the query failed). Consumers can
  replay the detection from it (libdbspec's conformance fixtures do). Nothing to do for consumers that ignore it.

### 2026-12-05 - format_version 2 (breaking)

Regexes follow a portable subset (README, "Regular expressions"; checked by `validate`).

- `engines.*.identification.version_pattern`: positional capture groups 1 = major, 2 = minor,
  3 = patch instead of named groups `(?<major>...)` (which Python's `re` cannot compile and .NET /
  Java / JS spell differently). Read the groups by number; a group that takes no part in the match
  counts as 0 (PostgreSQL 10+ reports `major.minor`). Without `version_query` (Sphinx) the pattern
  applies to the handshake's version text. `dbspecs test` checks the pattern on every target.
- `lexical.*.variables[].pattern` and every other spec regex outside `version_pattern` have no
  capture groups any more (`(?:...)`); consumers must not rely on groups there.
- `syntax.fulltext.manticore-query` `word_pattern` no longer uses look-ahead or `\w` / `\d`:
  a word is `[0-9]*[A-Za-z_\u0080-\uFFFF][A-Za-z0-9_\u0080-\uFFFF]*` (not digits only). Unlike
  `\w`, the class takes every non-ASCII BMP character as a word character.
- Consumers may compile spec regexes with any engine that supports the subset; `$` is end of input.
- New `protocols.*.detection_order` (required where several engines share a protocol; `mysql`:
  manticore, mariadb, sphinx, mysql) with a defined detection algorithm (README, "Engine
  detection"). Patterns alone are not exclusive (MySQL's matches every MySQL-protocol engine), so a
  consumer that ignores the order detects the wrong engine.
- `engines.sphinx` `version_pattern` now requires the `(...)` after the version
  (`3.9.1 (commit ...)`, `2.2.11-id64-release (...)`), so it no longer matches MySQL.

### 2026-12-04 - format_version 1 (baseline)

Starting point for consumers. Top-level sections: `format_version`, `engines`, `protocols`, `lexical`,
`capabilities`, `operations`, `queries` (each variant with its `sql` inlined), `syntax` (each grammar with its `ebnf`
inlined), `keywords` (by engine, then version), `verification` (optional; test results, not needed at runtime).
Field definitions: `schemas/*.schema.json` at this commit. The grammars (`syntax.*.grammars.*.ebnf`) use the EBNF
dialect described in README, "Syntax (EBNF)": W3C notation, version annotations `/* @since X */` / `/* @until X */`
on the next item, the built-ins (`identifier`, `unreserved_identifier`, `word`, `string_literal`, `text_string`,
`integer`, `number`, `expression`, `tokens`, `token`) and the exception `A - B`. A consumer that matches SQL against
the grammars has to implement all of it: without the exception or the annotations it accepts statements the server
rejects.
