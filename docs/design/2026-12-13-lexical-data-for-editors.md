# Lexical data for editors: split units, client commands, setting changes, token classes

- Status: Accepted (2026-12-14)
- Date: 2026-12-13
- Deciders: Harald Lapp (project owner)
- Requested by: libdbspec, roadmap steps 1 (splitting for every engine) and 2 (highlighting)
- Roadmap items: `lexical.split-corpus`, `lexical.client-commands`, `lexical.setting-changes`, `lexical.token-classes`

## Context

The lexical specs (bundle format 3) carry everything the reference lexer and splitter need
(`tooling/dbspecs/lexer.py`, README "Lexing and splitting"), and `tests/split/` checks the splitter on the servers.
What an editor and a script runner need beyond that:

- **Per unit**, more than its range: whether it is complete (ended by a terminator or separator) or the unfinished
  tail; whether it is a statement or a client command; the settings in force at its start. Today a `Unit` has `kind`
  (`statement` / `batch`), range and `repeat`, and the delimiter command and batch separator exist only as tokens.
- **Client commands**: the specs know `DELIMITER` (MySQL, MariaDB) and `GO` (SQL Server). The vendors' command-line
  clients have more (psql `\` meta-commands, sqlcmd `:r` / `:setvar`, the sqlite3 shell's dot-commands, the mysql
  client's `\G`, `source`, ...). Whether any of these belong in the specs is open.
- **Setting changes**: a `when` entry reads a session setting (`sql_mode`, `standard_conforming_strings`,
  `QUOTED_IDENTIFIER`). A script that changes the setting mid-way changes how the rest is lexed. A splitter cannot
  evaluate `SET sql_mode = CONCAT(@@sql_mode, ',ANSI_QUOTES')`; libdbspec's answer is to mark the unit, let the
  client read the value back from the server after running it, and split the rest with a derived profile. It needs
  to know, as data, which statements change which setting.
- **Token classes** for highlighting: stable names a client maps to colours. The lexer's token kinds
  (`whitespace comment executable-open ... batch-separator`, with `sub`) are close but not the list a highlighter
  wants: a `word` can be a reserved or non-reserved keyword, a data type, a function or a name.

## Proposed shape

1. **Split test units** (`schemas/split.schema.json`): an expected unit may be an object with `text` and optional
   `kind` (`statement` / `batch` / `client-command`), `complete` (default true; false only for the last unit),
   `changes_setting` (a setting name, see 3). Plain strings stay valid and mean a complete statement. The reference
   splitter returns the same fields (`show split --json`).
2. **Client commands** (`lexical.*.statements.client_commands`): a list of `{keyword, case_insensitive, form,
   effect, sources}`, where `form` says how far the command reaches (to the end of the line, as `DELIMITER` today) and
   `effect` is one of `changes-terminator`, `separates-batch`, `other` (passed to the client, never sent). The
   existing `client_delimiter_command` and `batch_separator` stay as they are; the list adds commands that only need
   to be recognised as "not SQL".
3. **Setting changes** (`lexical.*.setting_changes`): per setting used by a `when`, the token sequences that change
   it, written as word sequences with a slot for the setting name, e.g. `SET [SESSION | LOCAL] <name> =|TO`,
   `SET @@[session.]<name>`, `RESET <name>`, `SET <name> ON|OFF` (T-SQL), and for function forms
   (`set_config('<name>', ...)`) a call pattern. The splitter only marks a unit whose tokens match; it never reads
   the new value. Statements that change the setting for others only (`SET GLOBAL`) are listed with
   `scope: global` and do not mark the unit.
4. **Token classes**: a fixed enum in the schema and README ("Highlighting"), not per dialect: `keyword.reserved`,
   `keyword.nonreserved`, `type`, `function`, `identifier`, `identifier.quoted`, `string`, `number`,
   `comment.line`, `comment.block`, `comment.executable`, `operator`, `punctuation`, `parameter`, `variable`,
   `client-command`, `unterminated`, `unknown`. The mapping from lexer token to class is a rule in README applied by
   generic code (keyword classes from the keyword lists, `type` / `function` from the catalogue of the second note,
   context from the third). The dialect only adds data, never classes.
5. **A highlight corpus** (`tests/highlight/*.yaml`, like `tests/split`): a statement, the engines and versions, and
   the expected `(text, class)` list. Statements in it must run on the server (or be declared invalid), so the
   corpus cannot drift from what the engine accepts.

## How it is checked

- Split cases run unit by unit on every target, as today; an unfinished tail is checked by running it and expecting a
  syntax error. Client commands are checked by sending the script through the runner, which must not send them.
- Setting changes: for each listed form, run it on the server, read the setting back and compare with the expected
  value; a form the server rejects is narrowed by version.
- Token classes: the keyword classes against `show keywords rank`; `type` / `function` against the catalogues.

## Format and scope impact

Additive for the split tests (tests are not in the bundle at all today; if libdbspec wants them as fixtures, they
become a bundle section, which is itself additive). `client_commands` and `setting_changes` are new optional fields:
additive, as a consumer ignoring them splits exactly as before. The token class list is a new README section and a
new enum in a new schema: additive.

Scope: client commands of the command-line clients would be a new area (until now the specs describe the server's
language and two client conventions that every client honours).

## Decisions (2026-12-14)

1. **Client commands**: recognised, not described. DELIMITER and GO keep their effect on splitting; the common
   commands of the vendor clients (psql `\` commands, sqlcmd `:r` / `:setvar`, sqlite3 `.` commands, mysql `\G` /
   `source`) are listed only as "client command, never sent", with how far they reach (to the end of the line). No
   semantics, not versioned by client version.
2. **Corpora**: a separate fixture artefact. `dbspecs build` writes the split and highlight corpora next to the bundle
   (`dist/fixtures*.json`), versioned with it; `db-specs.json` stays as it is.
3. **search_path / USE**: statement facts of the classification (`changes_session`), not `setting_changes`, which stays
   limited to settings a lexical `when` reads.
4. **Executable comments**: the content is highlighted as SQL; only the markers (`/*!50001`, `*/`) get
   `comment.executable`.

Implemented 2026-12-16 (`lexical.token-classes`): README "Highlighting", `tests/highlight/`. One class more than
proposed: `comment.hint` (optimizer hints, `/*+ ... */`, are one token kept for the server, unlike a comment). `type`
and `function` stay unused until the catalogues and context rules exist.

## Open questions

1. Which client commands are in scope: only those that change splitting (`DELIMITER`, `GO`), or every command of the
   vendor clients so a script written for them runs in another client? psql meta-commands differ between psql
   versions; are those versioned by psql or by server?
2. Should the bundle carry the split and highlight corpora (fixtures for consumers), or do consumers keep reading them
   from the repository at a pinned commit?
3. Settings that do not change lexing but change meaning (`search_path`, `USE db`) also matter to a client; do they
   belong in `setting_changes` or in the statement facts of the classification note?
4. `comment.executable`: one class for `/*! ... */` as a whole, or the content highlighted as SQL with only the
   markers in that class (the lexer already lexes the content as SQL)?

## Alternatives

- **Token classes per dialect**: more freedom, but every client would map each dialect's classes to colours.
- **Evaluate settings in the splitter**: would need an expression evaluator and the server's current value; wrong
  for `CONCAT(@@sql_mode, ...)` and server defaults. Marking and re-reading is exact.
