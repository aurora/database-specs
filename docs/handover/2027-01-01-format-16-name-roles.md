# Name roles and completion from the grammar (format 16)

- Date: 2027-01-01
- Requested by: libdbspec roadmap step 4.4, ADR-0004 (completion level 2), for QueryMole
- Design: `docs/design/2026-12-13-grammar-coverage-diagnostics-and-identifier-roles.md`

## Why

Every name in the grammars was an `identifier`. The matcher could say that a name fits at the cursor, not whether a table, an index or a
new alias is meant. The completion rules (level 1) know that only for the clauses they describe; after `USE INDEX (`, `PARTITION (`,
`FOR UPDATE OF` or `UNION` they answer `unknown`, after `OVER` and `ON CONFLICT ON CONSTRAINT` wrongly columns and functions.

## Decisions

- The role is a suffix of the name instead of a new built-in per role (the first decision of the design note): the built-in
  still says which reserved words are allowed.
- A role can stand on a rule, because SQLite, Manticore and Sphinx write all names with one rule and lists of names serve several
  purposes (`column_list:column`, `column_list:new-column`).
- `alias` is a role of its own: after `SELECT` or `FOR UPDATE OF` a client offers the relations of the statement, after `FROM` the
  tables of the schema.
- Names with several possible kinds are alternatives in the grammar. `a.b` in an expression is alias and column, or schema and
  function, or column and field; the grammar cannot know, the client resolves it with its schema.
- Level 2 is an addition (`grammar`), `slots` is unchanged: a consumer without the matcher keeps its level 1 and its fixtures.
- The roles do not change what matches. Roles are for completion, not for errors: a name of the wrong kind is no
  syntax error.

## Tests

- `validate`: every name in `dml.*` and `query.*` has a role; the self tests check how roles are inherited and that they do not match.
- `tests/completion/*-grammar-names.yaml`: positions with the expected roles and words at every tested version. The completed
  statement runs on every target, and names of another kind in the same place fail there.
- `tests/name-roles/` (format-neutral, not in the bundle): every place of these grammars that gives a role and that a valid or
  semantically wrong example reaches at the newest version, except the optimizer hints. The name was replaced by one that does not exist, and where the server says what it misses, that confirms the role. Of 909
  cases the message confirms 418, 115 are new names with which any text runs; for the other 376 the role is only recorded.
- An audit replaced each role by a wrong one. The completion and diagnostics corpora noticed 29 %, with `tests/name-roles/` it is 80 % (494 of 617). Of the 123 others 26
  are in optimizer hints; most of the rest no example reaches at the newest version (SQL Server 2022, not 2025), or another place gives the name the same roles.
- The audit compared old and new grammars on 201,071 token sequences before the corrections below: the same answers.

## Corrected after the audit

- `SELECT a, FROM |` in MySQL and MariaDB expected only `'.'`, as a sure answer; now there is none, and the client uses the `slots`.
- SQL Server: the first argument of DATEADD, DATEDIFF, ... is an `option`, no expression; after a complete statement the starts of the next one are expected;
  no prefixes where the server takes none (types, MERGE INSERT, new columns of PIVOT / UNPIVOT); `UPDATE |` is not `loose`.
- Manticore: `t.weight()` is alias and function, `UPDATE Manticore.t1` schema and table.
- PostgreSQL: `FOR UPDATE OF` takes no schema, a column can have its database in front.
- Valid statements that were a sure error, from before the roles: MySQL `FOR UPDATE` in a CTE; PostgreSQL `x COLLATE "C" IS NULL`, `a = b IS NULL = c` and
  `TABLESAMPLE pg_catalog.bernoulli(10)`.

## Known limits

- The other areas (DDL, administration, session, procedural) have no roles of their own yet; names there come without one, except
  in the parts they take from `dml.*` and `query.*` (roadmap `syntax.identifier-roles`).
- `expected` is what the grammar takes, which can be more than makes sense: `UPDATE t SET` in MySQL also expects `alias` and `schema`.
- T-SQL names have up to four parts and can begin with dots, so after `x.` every part is possible; the alias in scope decides.
- Inside strings, hints and comments there is no answer, also where a language of its own has a grammar (optimizer hints, `MATCH()`).
- T-SQL statements without a grammar (`DECLARE @x int`) and without `;` end at the first word that can start a statement: a guess,
  marked `loose`.
- Only the text before the cursor counts: a CTE or alias defined after it is not seen by the grammar; `relations` has them.
- The reference matches the last statement again at every call: 1 to 20 ms for everyday statements, about 0.1 s in a
  T-SQL batch of 100 UPDATE, 4 s in an INSERT of 3,000 rows (README, "From the grammar", says what a client can keep).
- After every FROM of SQL Server `alias` and `column` are expected (`x.nodes(...)` of a correlated subquery); the grammar does not tell the first table of the
  outermost query apart.

## For the consumer

Read the suffix, carry it to the expected tokens (a role on a rule reaches the names inside: README, "Name roles"), then implement "From the
grammar". The fixtures for both are in `dist/fixtures.json` (`diagnostics`: `expected`; `completion`: `names`, `words`, `not_words`).
