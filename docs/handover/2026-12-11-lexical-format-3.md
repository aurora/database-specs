# Handover: lexical specs as data (bundle format 3)

- Date: 2026-12-11
- Branch: `lexical-format-3` (worktree `../database-specs-lexer`), based on `45c680c`
- For: sessions that work on database-specs while this lands, and consumers of the bundle
- Decision: libdbspec ADR-0002 ("A lexer from a machine-readable lexical spec")

## Why

libdbspec needs a lexer and statement splitter for every dialect, without knowing engines. The lexical specs
described much of what that takes only in notes: dollar-quote tags, the `_charset` prefix, the version in
`/*!80013 ... */`, `DELIMITER`, `GO`, blocks such as `BEGIN ATOMIC ... END`, number literals, backslash escapes under
`NO_BACKSLASH_ESCAPES`. The grammar checks had their own tokenizer with these rules in code (`ebnf.tokenize`: a
global number regex, a global operator list, `prefix == "_"`).

## What changed

| Area | Change |
|---|---|
| `schemas/lexical.schema.json` | `numbers` (required), `identifiers.word_pattern`, complete `operators` (+ `operator_words`), quote `tag` / `prefix_pattern` / conditional `escape`, comment `version_digits` and exact `open`, `batch_separator` object, `blocks` / `statement_start_after` / `labels` instead of `body_quoting`, `escape_outside_quotes`; `when` needs `value` and `effect` |
| `lexical/*.yaml` | all eight migrated; MariaDB `/*+` is a block comment until 12 and a hint since |
| `tooling/dbspecs/lexer.py` | new: the reference lexer and splitter (README, "Lexing and splitting") |
| `ebnf.tokenize` | now the reference lexer without variables and parameters; same results on every example |
| grammars | MySQL / MariaDB `':='`, T-SQL `'+='` etc., PostgreSQL `'&&'` and multi-character operator tokens written as one token, as the servers lex them |
| `dbspecs show tokens` / `show split` | new (`--sql` / `--file`, `--setting NAME=VALUE`, `--json` with UTF-8 byte offsets) |
| `tests/split/*.yaml`, `schemas/split.schema.json`, runner kind `split` | scripts the reference splitter splits; the units must match and each must run on the server |
| `servers.run_script` | batches from the splitter instead of its own `GO` regex |
| `build.py` | `FORMAT_VERSION = 3`; entry in `BUNDLE-FORMAT.md` |

## Verified

- `dbspecs validate`: all syntax examples give the same grammar result with the new lexer (140 differences at first,
  all from operators the grammars wrote as single characters; fixed in the grammars, not in the lexer).
- `dbspecs test --extended -j 4 --only split`: all split tests pass on all 63 targets (`postgresql-begin-atomic` only
  from 14).
- A full `dbspecs test --extended -j 4` (tooling changed); see the commit message for its result.
- libdbspec implements the same rules and matches the reference on 14,663 cases (every syntax example and split
  script, on the versions where lexical entries change and with each session setting).

## For sessions working on database-specs

- After changing `lexical/*.yaml`: `test --extended -j 4 --only syntax --only keywords --only split`.
- A new lexical rule a consumer must implement is a format change: `BUNDLE-FORMAT.md`, and `FORMAT_VERSION` if
  ignoring it gives wrong tokens.
- Grammars see `:=`, `+=`, `&&`, `::` and the other `operators` of the dialect as one token.

## Open

- Block rules are modelled on psql (PostgreSQL), `sqlite3_complete` (SQLite) and MariaDB's compound statements.
  MySQL has none on purpose (its client needs `DELIMITER` too). sqlcmd's handling of `GO` inside multi-line strings
  is not verified; the splitter never looks inside quotes.
- Manticore / Sphinx hex numbers are kept from the former tokenizer and marked unverified.
