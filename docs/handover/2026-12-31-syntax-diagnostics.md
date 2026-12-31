# Syntax diagnostics (format 15, additive)

- Date: 2026-12-31
- Requested by: libdbspec roadmap step 4.2 (syntax check with positions for QueryMole)
- Design: `docs/design/2026-12-13-grammar-coverage-diagnostics-and-identifier-roles.md`

## Why

The matcher only said "matches" or "does not". An editor needs the place, what fits there, and above all whether it may
show an error at all: a statement that is still being typed, or a grammar that is not sure, must not get a red line.

## Decisions

- Everything comes from data the bundle has (grammars, coverage, reserved words); the algorithm is in README "Syntax
  diagnostics". No `FORMAT_VERSION` bump.
- The status says how sure the answer is, the code what is wrong. `unknown` keeps range and expected tokens, so a client can still
  use them for completion.
- A reserved word taken as the qualifier of a name gave late places (`CHECK TABLE left` stopped at the end), hence the step back to
  the word. Following every way on which `identifier` took a reserved word separately was tried and dropped: it moved one place in
  about 5,000 invalid examples.
- The check of a unit is part of the reference (`diagnose_unit`), not left to the client. The class comes from the first words, so it
  changes while the user types; with the class's grammar alone `SET TRANSACTION`, `SAVE` or `BEGIN NOT` were errors. Hence an error of that grammar
  counts only when no other grammar gets further. T-SQL statements without `;` are divided where a statement can end and a new one starts.
- Tokens are divided, not the text: a mysqldump file has its statements in executable comments.
- MariaDB's ORACLE mode has a parser of its own; there everything that does not match is `unknown` (`other_grammar`).
- A corpus of its own instead of `error_at` in the syntax examples: the place differs by engine, and the examples are shared.
- A strict gap counts for the coverage only when the server runs the statement. Two examples (`SELECT SUBSTRING (1)`, `SELECT RANK (1)`)
  had turned off errors for 18 of 27 MariaDB grammars.

## Tests

- `tests/diagnostics/`: everyday mistakes and unfinished statements for all seven engines, confirmed by the servers' own errors.
- `validate`: the corpus at every tested version, and every valid example, whole and cut off at three tokens and inside one, goes through
  the check of a unit without an error. One-time checks at the newest version of each engine: every token of every valid example with its own
  grammar (about 90,000 places), and about 38,000 places at tokens and 27,000 inside tokens as units.
- An audit after the first version found what the corpus had missed, since it only checked one statement against a given grammar: errors for
  T-SQL batches, executable comments, SET STATEMENT, session settings and changing classes. The corpus has units since.
- Compared with the servers' positions for all invalid examples: the same place for 97 % on PostgreSQL 18, 95 % on SQLite 3.46 and
  MariaDB 11.8 (sure answers), 93 % on MySQL 8.4,
  85 % on SQL Server 2022 and 81 % on Manticore 32.1, whose own messages often point back to an earlier word.

## Known limits

- A stored function in MySQL or MariaDB named like a built-in with its own syntax (SUM, CAST, SUBSTRING, NOW) and called with a space
  before the parenthesis is reported as an error.
- The class decides the grammar. A typing mistake in the first word gives no class and `unknown`; in a T-SQL batch a
  statement whose grammar is not sure (`unknown`) takes the rest of the batch up to the next `;`.
- The SET STATEMENT prefix of MariaDB is not checked. `expected` can name a token that `A - B` rules out.
- One error per statement; nothing after the first one is checked.
- `expected` is long inside expressions (every operator and function word with its own syntax). Grouping is the client's choice.
- Statements without a grammar (`DROP TABLE`, `USE`, ...) are `unknown` (`no-grammar`).
