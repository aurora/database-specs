# Handover: SQL Server white space, letters and currency signs; comments left open (bundle format 12)

- Date: 2026-12-28
- For: sessions that work on database-specs, and consumers of the bundle (libdbspec, QueryMole)
- Origin: independent audits of the SQL Server grammars (71 findings); only the parts that change the lexer or the bundle
  are described here

## Why

| # | What a client saw | Example | Change |
|---|---|---|---|
| 1 | a valid statement copied from a web page was one long word | `SELECT a<U+00A0>FROM t` | word, variable and parameter patterns (data) |
| 2 | control characters and U+200B separate tokens on the server, not in the lexer | `SELECT a<U+200B>FROM t` | `extra_whitespace` |
| 3 | typographic quotes, dashes and symbols passed as letters of a name | `SELECT “a” FROM t` | word pattern (data) |
| 4 | the pattern for names without quotes took such names, and `@a` | `m²`, `a–b` | `unquoted_pattern` (data) |
| 5 | `\5` and `฿5` are money values, `₹5` is a syntax error | `SELECT \5` | currency signs (data) |
| 6 | a binary constant may continue on the next line | `0x1\` + line break + `2` | number pattern (data) |
| 7 | a comment without its end passed the syntax check | `SELECT 1 /* x` | syntax check; `may_stay_open` for SQLite, Manticore and Sphinx |

Evidence: every character of the Basic Multilingual Plane was tried on 14.0.3570 and 17.0.5065 at the start of a name,
inside a name, as white space, as a currency sign and in a variable; both versions agree on all of them. The examples of
query.expressions and dml.select repeat samples on every target.

## Decisions

- `word_pattern` covers every letter the server takes and leaves out what is certainly none (white space, dashes,
  quotes, most symbols). It stays wider than the server for scripts newer than its Unicode version: accepting too much is
  better than rejecting valid SQL.
- `unquoted_pattern` is the opposite, narrow on purpose: it decides whether a client may leave out the quotes.
- White space that Unicode does not name is data (`extra_whitespace`), so no engine name appears in a lexer.
- An open comment is a syntax error unless the comment rule says `may_stay_open`: MySQL, MariaDB, PostgreSQL and SQL Server
  refuse it, and the exception should be visible in the data. The lexer, the splitter and the highlighter still return the token as
  `unterminated`; only the check against a grammar rejects it.

## Consumers

- Whitespace is `White_Space` or a match of `extra_whitespace`, everywhere the README says whitespace (step 3 of "Lexing
  and splitting").
- Syntax check: an unterminated string, quoted name or comment makes the statement invalid; a comment not if its rule has
  `may_stay_open: always` (Manticore, Sphinx), or `with-content` and at least one character follows `open` (SQLite rejects
  `SELECT 1 /*`, the other two take it).

## Tests

- `tests/highlight/sqlserver-white-space.yaml`, `tests/split/sqlserver-white-space.yaml`
- examples in `syntax/dml/select` and `syntax/query/expressions` (every engine for the open comment)

## Known limits

- `EXEC p;2` (a numbered procedure) is one statement for the server and in the grammar, but the splitter ends the unit at
  the `;` unless the client sends batches.
- Characters outside the Basic Multilingual Plane were only sampled. The other engines' extra white space was not tried.
