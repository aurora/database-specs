# Handover: lexical and highlighting faults found by QueryMole (bundle format 10)

- Date: 2026-12-28
- Branch: `claude/querymole-gate-findings-7317c6`, based on `cf4b088`
- For: sessions that work on database-specs, and consumers of the bundle (libdbspec, QueryMole)
- Decision: findings 5 and 6 by the owner (below); the others are corrections

## Why

QueryMole compared the answers of its own highlighter and statement splitter with those of libdbspec, which implements
the rules of this repository, on a set of scripts for MySQL and MariaDB. Most differences were faults of QueryMole. Six
groups pointed here. Each was treated as a claim and checked on real servers first; all six were confirmed.

## Findings

| # | What the client saw | Example | Change | Commit |
|---|---|---|---|---|
| 1 | a user variable was cut at the first letter outside ASCII | `SET @größe = 1` | variable pattern (data) | `266288b`; other dialects `95781c5`, `e71df04` |
| 2 | MariaDB content was read as SQL that the server skips | `SELECT 1 /*!50700 , 2 */` | `version_excluded` | `266288b` |
| 3 | data types had the class of a keyword | `CREATE FUNCTION f(a INT) RETURNS INT ...` | `parameter_lists`, more data | `9485ddb` |
| 4 | a keyword read as a name, a name as a number, a host as a variable | `SHOW TABLE STATUS`, `t.1b`, `user@localhost` | data, `digit_names_after`, `hosts` | `65acdb3` |
| 5 | column names had the class of a keyword | `SELECT id, name FROM t` | `operand_names` | `2fffb4f` |
| 6 | a routine in an executable comment was cut at each `;` | `/*!50003 CREATE PROCEDURE p() BEGIN SELECT 1; SELECT 2; END */;` | splitter option `whole_executable_comments` | `c19808e` |

Evidence. Findings 1 and 2 were probed on MySQL 5.7.44, 8.4.13, 9.7.4 and MariaDB 10.2.44, 10.4.34, 10.11.19, 11.4.13,
13.1.2; finding 4 on the same servers without MariaDB 10.4 and 11.4:

- 1: every server accepts the name. Other dialects: accepted by SQL Server 2022, SQLite 3.55.0, MariaDB 11.4 (`:name` in
  Oracle mode), Manticore 29.9.0 and 32.1.3; Manticore 25.0.0 to 28.6.6 answer with a syntax error.
- 2: MariaDB skips `/*!50700` to `/*!99999`, already in 10.2.44. `/*M!` has no such range. The former note in the spec
  was wrong.
- 3: also wrong for the types in `JSON_TABLE(... COLUMNS (...))`, `DECLARE`, `JSON_VALUE(... RETURNING type)` (MySQL) and
  cursor parameters (MariaDB). The MariaDB grammar now describes the `COLUMNS` list of `JSON_TABLE`.
- 4: `t.1b`, `t.1`, `t.1e5` and `t.0x1` are names, but not after a quoted name or a space (syntax error).
  `user@localhost` and `user @localhost` are valid, `user@ localhost` is not.
- 5: the class followed the keyword list alone, so every non-reserved word was a keyword wherever it stood.
- 6: six servers (three MySQL, three MariaDB) accept the comment sent whole, and the created procedure runs. The vendors'
  command-line clients cut it as the splitter did.

Found on the way: MySQL reads five version digits in `/*!` up to 8.0 (5.6.51, 5.7.44, 8.0.11, 8.0.20, 8.0.46) and six in
8.2.0, 8.3.0, 8.4.0, 8.4.13 and 9.7.4 (`db63df9`, data only).

## Decisions

The owner chose option B for both.

**Finding 5, non-reserved words as column names**

- A: change nothing; the client draws `keyword.nonreserved` like a name. `BEGIN`, `COMMIT` and `TRUNCATE` lose their colour.
- **B: a rule as data**: the tokens before and after the word decide, only in the DML statements the data names, with a
  list of exceptions. One small new rule kind for consumers.
- C: decide by the grammar. Exact, but needs a statement that parses, which an editor does not have while typing.

It is set up for MySQL and MariaDB only.

**Finding 6, `;` inside an executable comment**

- A: change nothing. Dumps set `DELIMITER`, so they work.
- **B: a splitter option.**
- C: always keep the comment whole.

The option is off by default because the reference splitter reproduces the vendors' clients, and because the whole
comment is not always right: `/*!50003 SELECT 3; SELECT 4 */` sent whole is an error on every probed server. A graphical
client that wants to run a routine from such a comment turns it on.

## What consumers must implement

The entry "format_version 10" in `BUNDLE-FORMAT.md` lists every field, the splitter option and the change to the
fixtures, with the README section that has the rule. Finding 1 and the version digits are data only.

Completion follows the classes: in `GROUP_CONCAT(name ORDER BY name |)` the second `name` is now a complete operand, so
only keywords are offered, as for any other column name.

## Verified

| State | Command (`dbspecs`) | Result |
|---|---|---|
| `95781c5` | `test --extended`, all MySQL and MariaDB targets: syntax, split, test cases, highlight, completion | 91,964 results, 0 failed |
| `95781c5` | `test --extended`, SQL Server, SQLite, Manticore: syntax, split, test cases, highlight | 8,842 results, 4 failed: Manticore up to 28.6 (finding 1), fixed in `e71df04` |
| `e71df04` | `test --extended`, all 137 targets: split, highlight, completion | 2,161 results, 57 failed: 56 times invalid SQL in the new case `mysql-context-operands`, fixed in `3c1ca04`; once Manticore 28.6 did not start |
| `3c1ca04` | the failed selections again | 56 and 10 results, 0 failed |
| `a419d80` (first merge of `main`) | `test`, the 28 default targets: `syntax:dml.select`, split, highlight | 3,857 results, 0 failed |
| `339e180` (second merge of `main`) | `test --extended`, all MySQL and MariaDB targets: `syntax:dml.select` | 13,093 results, 0 failed |
| `209c714` (third merge of `main`) | `test --extended`, all MySQL and MariaDB targets: `syntax:dml.select`, split, highlight, completion | 17,294 results, 3 failed: `mariadb-context` on the new targets 10.6.16, 10.11.6 and 11.0.4, which had no keyword list; fixed in `94a60ba` |
| `94a60ba` | `test --extended`, the ten new MariaDB targets: the same selection, keywords, inventory | 1,386 results, 0 failed |

`validate` is ok on the last state.

Not rerun on servers: the integration tests and all syntax specs except `dml.select` since `95781c5`; for the engines
other than MySQL and MariaDB, split and highlight on the older versions since `e71df04` / `3c1ca04` and on the default targets
since the first merge, and completion since `e71df04`.

## Known limits

- 3: `DECLARE` with more than four names, a column called `nested`, and `ROW` / `TYPE OF` types get no type class.
- 4: `user @localhost` with a space is valid, but the host stays a variable.
- 5: `SELECT name n` (alias without `AS`); statements that start with another word (`EXPLAIN SELECT`,
  `CREATE VIEW ... AS SELECT`); columns called `error`, `empty`, `nowait` and the other words of the rule's `not` list.

## Open

- MySQL 8.1 was not checked for the number of version digits; the spec puts the change there.
- Manticore between 28.6.6 and 29.9.0 was not checked for finding 1. Sphinx was not checked; its words are ASCII only.
- `operand_names` for the other dialects, once their corpus and servers confirm it.
