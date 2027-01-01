# Name roles and completion from the grammar (format 16)

- Date: 2027-01-01
- Requested by: libdbspec roadmap step 4.4, ADR-0004 (completion level 2), for QueryMole
- Design: `docs/design/2026-12-13-grammar-coverage-diagnostics-and-identifier-roles.md`

## Why

Every name in the grammars was an `identifier`. The matcher could say that a name fits at the cursor, not whether a table, an index or a
new alias is meant. The completion rules (level 1) know that only for the clauses they describe; after `USE INDEX (`, `PARTITION (`,
`OVER`, `FOR UPDATE OF`, `ON CONFLICT ON CONSTRAINT` or `UNION` they answer `unknown`.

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
- The grammars match the same statements as before. Roles are for completion, not for errors: a name of the wrong kind is no
  syntax error.

## Tests

- `validate`: every name in `dml.*` and `query.*` has a role; the self tests check how roles are inherited and that they do not match.
- `tests/completion/*-grammar-names.yaml`: positions with the expected roles and words at every tested version. The completed
  statement runs on every target, and names of another kind in the same place fail there.
- One-time check on the newest versions (SQL Server 2022): in the valid examples of `dml.*` and `query.expressions` each name was replaced by
  one that does not exist, and the kind the server missed ("Unknown column", "Table ... doesn't exist") compared with the roles. In about 6,300
  replacements the server confirmed about 4,100 roles. What was wrong was corrected (the target of `SELECT INTO`, the
  procedure in CALL, `table.column` in Manticore, UNPIVOT); about 140 messages still differ from the role, grouped by message and role, with two read of each group, these
  are ones that word it otherwise ("relation" for a sequence, "Must declare" for a variable, a missing column of the missing table). The rest ran (new names, tables whose
  name is checked later) or gave an error that says nothing about the name. This check is not part of `dbspecs test`.

## Known limits

- The other areas (DDL, administration, session, procedural) have no roles of their own yet; names there come without one, except
  in the parts they take from `dml.*` and `query.*` (roadmap `syntax.identifier-roles`).
- `expected` is what the grammar takes, which can be more than makes sense: `UPDATE t SET` in MySQL also expects `alias` and `schema`.
- T-SQL names have up to four parts and can begin with dots, so after `x.` every part is possible; the alias in scope decides.
- Inside strings, hints and comments there is no answer, also where a language of its own has a grammar (optimizer hints, `MATCH()`).
- T-SQL statements without a grammar (`DECLARE @x int`) and without `;` end at the first word that can start a statement: a guess,
  marked `loose`.
- Only the text before the cursor counts: a CTE or alias defined after it is not seen by the grammar; `relations` has them.

## For the consumer

Read the suffix, carry it to the expected tokens (a role on a rule reaches the names inside: README, "Name roles"), then implement "From the
grammar". The fixtures for both are in `dist/fixtures.json` (`diagnostics`: `expected`; `completion`: `names`, `words`, `not_words`).
