# Grammar coverage, matcher diagnostics and identifier roles

- Status: Accepted (2026-12-14); coverage implemented 2026-12-27 (README "Grammar coverage": generated, not curated; the
  diagnostics implemented 2026-12-31, README "Syntax diagnostics": a corpus of its own, `tests/diagnostics/`, instead of
  `error_at` in the examples, since the place differs by engine; the
  inventory condition is an `open` scope rule naming the spec; `incomplete` added for missing forms and strict gaps)
- Date: 2026-12-13
- Deciders: Harald Lapp (project owner)
- Requested by: libdbspec, roadmap step 4 (syntax check with positions) and completion level 2 (libdbspec ADR-0004)
- Roadmap items: `syntax.grammar-coverage`, `syntax.matcher-diagnostics`, `syntax.identifier-roles`; existing
  `query.expressions`, `syntax.show-statements`

## Context

The syntax specs are curated, documentation-level grammars (18 specs, 100 EBNF files on 2026-12-13); the matcher in
`tooling/dbspecs/ebnf.py` answers "matches / does not match". A syntax check in an editor needs more:

- **Coverage**: an editor may only say "error" where the grammar describes the whole statement. Grammars that use the
  loose built-ins `expression` / `tokens` accept anything there; a statement without a grammar says nothing at all.
- **Diagnostics**: the first token the grammar cannot take, the tokens it expected there, and the difference between
  "input ended" (still typing) and "wrong here", with a stable code.
- **Identifier roles**: every name in the grammars is the built-in `identifier`; the nonterminal names
  (`table_name`, `column_name`) carry the meaning only for a human. Completion level 2 needs to know that the
  expected token at the cursor is a table reference, a column reference, a new alias.

## Proposed shape

**Coverage**, per syntax spec, grammar and version range, generated where possible and curated where not:

```yaml
# syntax/dml/delete/syntax.yaml
coverage:
  mysql:   [{ since: "5.7", level: partial, loose: [where_clause, order_clause] }]
  sqlite:  [{ since: "3.35", level: complete }]
```

`level`: `complete` (no loose built-ins reachable, and every inventory item of the statement is covered),
`partial` (loose built-ins reachable; `loose` names where), `absent`. `validate` computes the reachable loose
built-ins itself and refuses `complete` if any are reachable; `complete` also needs the scope classification of the
statement's inventory items to have no `open` items.

**Diagnostics** in the reference matcher (`ebnf.py`, `dbspecs show syntax ... --diagnose --json`): `{status: ok |
incomplete | error | unknown, range, found, expected: [tokens or token classes], code}`. `error` only where the
coverage is `complete` for the path that failed; inside a loose part the answer is `unknown`. Expected tokens are
literals plus the built-in classes (`identifier`, `string_literal`, `number`, ...) and roles (below). The corpus
reuses the syntax examples (`expect: invalid` gains an optional `error_at` with the expected range), confirmed with
the position the server reports (`errors.location-patterns`).

**Identifier roles** in the EBNF dialect, as an annotation on the next item, like `@since`:

```ebnf
table_ref   ::= ( /* @role schema */ identifier '.' )? /* @role table */ identifier
                ( 'AS'? /* @role alias-def */ identifier )?
cte         ::= /* @role cte-def */ identifier ( '(' /* @role column-alias-def */ identifier_list ')' )? 'AS' '(' select ')'
```

Roles from a fixed list: `schema`, `table`, `column`, `function` (references); `alias-def`, `cte-def`,
`column-alias-def`, `new-name` (definitions). Other names (constraint, index, user, variable) can be added as the
statements need them. The matcher reports the role with the expected token, so completion level 2 knows the slot.

## How it is checked

- Coverage: `validate` (reachability of loose built-ins, consistency with `scope/`), and the corpus: a statement with
  `complete` coverage must reject every invalid example the server rejects with a syntax error.
- Diagnostics: invalid syntax examples with `error_at`, checked offline against the matcher and on the servers against
  the reported position.
- Roles: every role-annotated name in an example is resolved against the test fixture where a fixture object exists
  (a `@role table` name must be a table on the server).

## Format and scope impact

- `coverage` is a new optional field of the syntax specs: additive. But it changes what consumers may conclude: a
  consumer that reports errors without reading it gives wrong answers. libdbspec does not report errors yet, so the
  field can be added before any consumer relies on the absence.
- The `@role` annotation is new EBNF dialect syntax. The reference (`ebnf._ANNOTATION`) only reads `@since` /
  `@until` and treats the rest of a comment as a comment, so a consumer built the same way still matches correctly:
  additive for matching (BUNDLE-FORMAT.md entry, no bump). A consumer that rejects unknown annotations would need
  the README to say they are ignorable; it does not say so today. Should a later role change
  matching (a role that restricts which words are allowed), it would be breaking.
- Diagnostic codes are a new stable list in README.
- Scope: the curated grammars were documentation-level ("not a parser grammar", README). Complete coverage and
  diagnostics move them towards parser grammars for the statements that reach `complete`; that is a change in what
  the project promises.

## Decisions (2026-12-14)

1. **Granularity**: per path, as proposed (`level: partial` with `loose: [...]`); a diagnosis may say `error` only on a
   path that reaches no loose built-in. `validate` computes the reachability itself.
2. **`complete`** is claimed only for versions with a test target (inventory and examples checked); between targets
   the usual range rules apply, versions outside the tested ones answer `partial`.
3. *(Replaced on 2027-01-01, below.)* **Identifier roles become new built-ins** (`table_ref`, `column_ref`, ...), not annotations. This changes the
   built-in list: a breaking change of the bundle format (`BUNDLE-FORMAT.md` entry and a `FORMAT_VERSION` bump when it
   lands).
4. **Expected tokens**: a flat list of literals plus built-in classes and roles, without duplicates and without further
   grouping; how to present them is the client's choice.
5. **Order**: coverage and diagnostics first (they work at once for statements and clauses without expressions:
   DDL, FROM, transactions); `query.expressions` next, then roles inside expressions.

**Replaces decision 3 (2027-01-01):** a role is a suffix of the name, `label:table`, on a built-in or a rule. Since the decision
the grammars got five kinds of names that differ in the words they allow (`identifier`, `unreserved_identifier`, `plain_identifier`, `word`,
`label`); a built-in per role would lose that or need five variants of each. Still breaking (format 16). Done for `dml.*` and
`query.*`; README "Name roles", `docs/handover/2027-01-01-format-16-name-roles.md`.

## Open questions

1. Coverage per statement or per clause? A `SELECT` with a complete `FROM` but loose expressions could report errors
   in `FROM`; the proposal says per path, which is per clause in effect. Is that worth the complexity?
2. Is `complete` a claim per version series (checked by the inventory) or only for the versions with a test target?
3. Roles as annotations on `identifier`, or as built-in nonterminals (`table_ref`, `column_ref`) that the matcher
   treats as `identifier`? The second reads better in the diagrams but changes the built-in list (breaking).
4. Expected-token sets in grammars with many optional parts grow large; should the matcher group them (all keywords
   of a clause) or leave grouping to the client?
5. Order with `query.expressions`: without it, no `SELECT` reaches `complete`; roles in expressions (column and
   function references) depend on it.

## Alternatives

- **Generate parser grammars from the engines' yacc / Lemon sources**: exact for MySQL / MariaDB / PostgreSQL /
  SQLite, but unreadable as documentation, no SQL Server grammar exists, and the inventory already uses those
  sources for completeness checks.
- **Roles from nonterminal names** (`*_name` means a name of that kind): no dialect change, but implicit and
  inconsistent across 100 files; a renamed nonterminal would silently change completion.
