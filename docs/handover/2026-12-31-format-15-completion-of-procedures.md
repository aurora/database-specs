# Format 15: completion of procedures and of names in strings

- Date: 2026-12-31. Format: 15 (breaking: a new clause slot).
- For: libdbspec, completion (README, "Completion").

## Why

The bundle has the system procedures with their parameters and SQL Server's time zones and USE HINT names (section `objects`),
but no position asked for them: `EXEC |` was `unknown`, `CALL sys.|` gave tables, columns and functions, and inside a string there
was nothing to complete.

## Decisions

- One slot `procedure` for every position that names an existing procedure (EXEC, CALL, DROP / ALTER / SHOW CREATE PROCEDURE).
- EXEC gets a rule of its own (`arguments: true`), since its arguments have no parentheses. CALL keeps the rules of a call: its
  arguments are expressions.
- `argument` stands for "the name of a parameter fits here". While `@...` is typed it can also be a variable; the client offers both.
- The signature of a procedure says `kind: procedure`, so that a client looks into its procedures, not into the functions.
- In a string the whole content is replaced, not a word: time zone names contain spaces.

## Tests

`tests/completion/*.yaml`, block "procedures and names in strings"; every completed statement runs on the servers, the
`reject` texts fail there. `validate` wants a case for every opener and every string rule.

## Limits

- T-SQL calls without EXEC (first statement of a batch), `EXEC (...) AT server`, `ALTER ROUTINE`, and `name => value` of PostgreSQL
  are not described: `unknown` or the general rules.
- After a complete EXEC argument the answer is `keyword`; it stands for OUTPUT as well as for the start of the next statement.
- After CALL a column is still among the slots (the general rule of a call), although only MySQL's and PostgreSQL's expressions
  without columns run there.
- `time-zone` is described for SQL Server and PostgreSQL's AT TIME ZONE only, not for SET TIME ZONE or MySQL's CONVERT_TZ.

## For the consumer

Implement `strings`, `slot: procedure` and `arguments` as in README "Completion"; the reference is `tooling/dbspecs/completion.py`
(`_complete_procedure`, `_procedure_call`, `_named_argument`, `_string_rule`). `dist/fixtures.json` has the cases.
