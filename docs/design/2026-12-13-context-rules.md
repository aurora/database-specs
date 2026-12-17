# Context rules for highlighting and completion (level 1)

- Status: Accepted (2026-12-14)
- Date: 2026-12-13
- Deciders: Harald Lapp (project owner)
- Requested by: libdbspec, roadmap steps 2 (highlighting) and 2a (completion level 1, libdbspec ADR-0004)
- Roadmap items: `lexical.highlight-context`, `lexical.completion-context`, `lexical.completion-corpus`

## Context

Two editor features need to know more about a token than the lexer can say, long before the grammars are complete
enough to parse (`syntax.grammar-coverage`):

- **Highlighting**: a non-reserved keyword followed by `(` is a function call (`count(`, MySQL `CHAR(`); a keyword
  after `.` is a name (`t.order`); `LIMIT` is a keyword in `SELECT ... LIMIT` but may be a column name elsewhere.
- **Completion, level 1** (ADR-0004): at an offset, which slots fit (keyword, function, data type, schema, table,
  column, new alias), which relation a qualifier `o.` refers to, which relations are in scope (tables with aliases,
  CTEs, derived tables), which text the choice replaces, and which function argument the cursor is in. libdbspec
  computes this with generic code over the tokens of one unit; the engine knowledge has to be data here.

This is a new kind of content: rules that describe where things occur in a statement without a full grammar. They are
approximations by design and must answer unknown where they cannot decide.

## Proposed shape

One rule file per dialect, `context/<dialect>.yaml` (dialect = lexical id), with versioned entries as everywhere:

```yaml
dialect: mysql
clauses:                       # keyword sequences that open a clause, and what its items are
  - open: [[FROM], [JOIN], [STRAIGHT_JOIN], [UPDATE], [INTO], [TABLE]]
    slot: relation             # a table reference: [schema .] table [[AS] alias]
  - open: [[SELECT], [WHERE], [ON], [HAVING], [GROUP, BY], [ORDER, BY], [SET]]
    slot: expression           # column, function, keyword of the expression grammar
  - open: [[CREATE, TABLE]]
    slot: new-name
relation:
  alias: { keyword: AS, optional: true, not_followed_by_clause_keyword: true }
  qualifier: "."
  cte: { open: [WITH, RECURSIVE?], name_then: AS }
functions:
  call: "("                    # a word followed by ( is a call where the catalogue lists it
names_after: ["."]             # any word after . is a name (highlighting)
```

- **Slots** are a fixed list: `keyword`, `function`, `type`, `schema`, `table`, `column`, `relation` (schema or
  table), `new-name`, `new-alias`, `expression` (column, function, keyword), `unknown`.
- **Scopes**: a parenthesised `SELECT` starts a nested scope; a CTE is in scope for the rest of the statement after its
  definition (and in itself with `RECURSIVE`); a derived table's alias is in scope with the columns its select list
  names where they are plain names or aliased.
- **Highlighting rules** reuse the same file: `names_after`, the function-call rule, and words that are keywords only in
  clause position.

The **corpus** (`tests/completion/*.yaml`): a statement with a cursor marker, engines and versions, and the expected
answer in libdbspec's shape (slots, qualifier resolved, relations in scope, replace range, signature help), including
cases whose expected answer is `unknown`.

## How it is checked

- `dbspecs show complete -e mysql -v 8.4 --sql 'SELECT o.| FROM orders o'` as the reference, with `--json`.
- A corpus case whose answer names an object slot is completed with a real object of the test fixture and run on the
  server: if the completed statement fails, the rule (or the case) is wrong. The relations-in-scope answer is checked
  the same way (each alias must resolve to the expected table).
- Unknown answers are checked only by the corpus: a rule that answers something where the case says unknown fails.

## Format and scope impact

A new top-level bundle section `context` (additive). The slot list, clause semantics and the scope rules form a small
language that libdbspec implements: every later addition to it (a new slot, a new rule kind) is breaking.

Scope: database-specs so far describes what an engine accepts; these rules describe how an editor reads an incomplete
statement. That is an extension of scope, justified because the rules are engine facts (which keywords open a table
reference in this dialect) that a client otherwise hard-codes per engine.

## Decisions (2026-12-14)

1. **Rule language**: curated rules in their own small format; `validate` checks them against the grammars (the clause
   keywords must occur in the syntax specs). More can be derived from the grammars as their coverage grows.
2. **Scope depth at level 1**: nested subqueries, CTEs (`WITH [RECURSIVE]`) and derived tables with their plain column
   names. `LATERAL`, `USING` columns and `UPDATE ... FROM` answer unknown at first.
3. **Per dialect**: one file per lexical dialect; duplicates between MySQL and MariaDB are accepted (no inheritance,
   as `extends` is lineage only).
4. **Reference**: a Python implementation in database-specs (`dbspecs show complete`), as for the lexer; libdbspec
   implements against it with generated fixtures.
5. **Signature help**: the innermost call with its argument index, plus the enclosing calls as a list.

Implemented for highlighting 2026-12-16 (`lexical.highlight-context`): `context/<dialect>.yaml` with a `highlight`
section (README "Highlighting", "Context rules"); completion (`lexical.completion-context`) adds its own sections to the
same files. The grammar check covers the rule words; function names (CAST, CONVERT) are left to the function
catalogue. An audit added guards against wrong classes (`not_names`, `unless_after`, calls after FROM and after a
qualifier, typed parameters) and a negatives case per dialect.

Implemented for completion 2026-12-17 (`lexical.completion-context`, `lexical.completion-corpus`): the `completion`
section of the same files (README "Completion"); the corpus checks every completed statement on the server instead of
filling slots from a fixture schema. Type positions reuse the highlight rules. An audit added scope rules (set-operation
branches, derived tables see outer tables only after LATERAL / APPLY, INSERT targets hidden in their SELECT, T-SQL
`UPDATE x ... FROM t x` resolved), `stop` / `skip` / `in` / `unless_after` in the rules, `reject` texts in the corpus
and a check that every opener decides a case.

## Open questions

1. Is a rule language that is not a grammar acceptable in database-specs, or should level 1 rules be derived from the
   grammars (the clause keywords before a `table_name` nonterminal), with only the missing parts curated?
2. How far do scopes go at level 1: nested subqueries, `LATERAL`, `USING` columns, `UPDATE ... FROM`? Everything else is
   unknown.
3. Per dialect or per engine? MySQL and MariaDB share most rules; derived engines get their own files elsewhere
   (CLAUDE.md), which here would duplicate them.
4. Is the reference implementation (`show complete`) in Python a separate piece from libdbspec's, or does libdbspec's
   implementation become the reference through generated fixtures (as for the lexer)?
5. Signature help needs the argument index only; is the call nesting (an argument that is itself a call) part of the
   answer?

## Alternatives

- **Rules hard-coded in libdbspec**: faster, but engine knowledge in code (libdbspec ADR-0001), not checkable here.
- **Wait for the grammars** (completion level 2): precise, but tied to `query.expressions` and complete grammars for
  every statement; ADR-0004 rejects waiting for it.
