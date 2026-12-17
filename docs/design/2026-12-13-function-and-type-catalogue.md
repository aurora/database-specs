# Function and data type catalogue

- Status: Accepted (2026-12-14)
- Date: 2026-12-13
- Deciders: Harald Lapp (project owner)
- Requested by: libdbspec, roadmap steps 2 (highlighting) and 2a (completion and signature help, ADR-0004)
- Roadmap items: `lexical.functions` (amended), `lexical.data-types` (new)

## Context

Highlighting needs to know whether a word is a built-in function or a data type; completion needs the candidates for
a function or type slot; signature help needs a function's parameters at the cursor. All three want the same data,
per engine and version. Today there is none in the bundle: the inventories (`inventory/<engine>/<version>.yaml`)
hold function and type *names* from the parsers and server catalogues (`func:` items, `pg_proc`, `sys.types`,
`item_create.cc`, Manticore's `g_dFuncs`), classified in `scope/` as `planned` with `roadmap: lexical.functions`.
The keyword lists are the precedent: generated per tested version, never hand-edited, checked against the server.

## Proposed shape

A new directory per kind, next to `keywords/`, with one file per engine and version, and a bundle section each:

```yaml
# functions/postgresql/17.yaml
engine: postgresql
version: "17"
complete: true            # every built-in is listed (as keyword lists)
functions:
  - name: string_agg
    kind: aggregate          # scalar | aggregate | window | table | procedure
    category: string         # fixed list: numeric, string, date-time, json, spatial, ...
    signatures:
      - params:
          - { name: value, type: text }
          - { name: delimiter, type: text }
        returns: text
      - params: [{ name: value, type: bytea }, { name: delimiter, type: bytea }]
        returns: bytea
    syntax: call             # call | keyword-call (CAST(x AS t), EXTRACT(f FROM x)) | niladic (CURRENT_DATE)
    description: Joins the non-null input values into one string, with the delimiter between them.
    docs: https://www.postgresql.org/docs/17/functions-aggregate.html
    since: "9"
```

- A parameter may be `optional: true` or `variadic: true`; `type` is the engine's type name or a pseudo-type of a
  small fixed set (`any`, `any-numeric`, `same-as-1`, ...) where the engine is generic.
- `syntax` covers functions that are not `name(args)`: they need a grammar of their own (`query.expressions`) and the
  catalogue only names them.
- Data types (`types/<engine>/<version>.yaml`): `name`, `aliases`, `params` (length, precision / scale, ...,
  each optional or required), `category` (integer, decimal, float, string, binary, date-time, boolean, json, spatial,
  other), `docs`, `description`, `since`.
- **Descriptions** are one sentence, written here, never copied or paraphrased line by line from the manual; `docs`
  links the source. A function without a description is fine; a copied one is not.
- **Lookup** for an untested version follows the keyword-list rule (README "Keyword lists").

## How it is generated and checked

- Names and, where the server has them, signatures come from the server (`pg_proc` / `pg_aggregate`,
  `sys.objects` + `sys.parameters` for system functions, SQLite `pragma_function_list` with `narg`), or from the
  inventory where it does not (MySQL / MariaDB: `item_create.cc` and the grammar; Manticore: `g_dFuncs`). A
  `dbspecs functions` command (like `dbspecs keywords`) regenerates the generated part; kinds, categories,
  descriptions and `docs` are curated in a separate overlay file that `validate` keeps in step with the names.
- `test` checks every listed function exists on its versions (a call with the declared argument count must not fail
  with "unknown function") and that `complete: true` lists hold everything the server lists. Return types are
  checked where the server can report them (PostgreSQL `pg_typeof`, MySQL a `CREATE TABLE ... AS SELECT` column).
- `scope/` rules for `func:` items move from `planned` to `covered` as the lists arrive.

## Format and scope impact

Two new top-level bundle sections (`functions`, `types`): additive. Fixed enums (`kind`, `category`, `syntax`, the
pseudo-types) are part of the format from the start; new values later are breaking. The descriptions are a new kind
of content (prose per item), which the project so far kept to notes.

## Decisions (2026-12-14)

1. **PostgreSQL**: every `pg_proc` entry is listed, so `complete: true` stays checkable; undocumented ones carry
   `internal: true` (completion hides them, highlighting still knows them).
2. **Parameter types**: the engine's own type name, plus a small fixed set of pseudo-types for generic parameters
   (`any`, `any-numeric`, `same-as-1`, ...); the category belongs to the type in the type catalogue.
3. **Descriptions**: optional. Signature and documentation link are required for every function; short descriptions
   in our own words follow, the common functions first.
4. **Kind**: a list (`kinds: [aggregate, window]` for `sum`, `[window]` for `row_number`).
5. **System procedures** (`sp_*`, `CALL sys.*`) belong in the function catalogue (`procedure` kind);
   `lexical.system-objects` keeps the views, tables and DMVs.
6. **Storage**: one generated file per tested version (like `keywords/`, never edited by hand); `dbspecs build` merges
   them into ranges for the bundle.

Implemented for data types 2026-12-16 (`lexical.data-types`): README "Data types". Instead of one generated file
holding everything, the curated part (category, params, docs, descriptions) is `types/<engine>.yaml` and the
generated part (`type-lists/`) only records what each server accepts and reports; validate keys them by spelling.
The proposed per-type `since` became version ranges per spelling, computed at build from the lists (`column`, `cast`,
`strict`, `reported`).
Categories grew beyond the proposal (bit, xml, network, uuid, range, text-search, vector, enum) to cover the engines'
types. The highlight class `type` is applied by context rules (`lexical.highlight-context`), not by name alone.

Functions, first part 2026-12-16: PostgreSQL and SQLite (README "Functions"). As for the types, the generated lists
(`function-lists/`) carry what the server says, the curated file only additions; documentation links and the internal
marker come from the PostgreSQL book index, not from curation. pg_description texts are not used (vendor prose).

Functions for all engines 2026-12-16, revised after an audit: engines without a catalogue are probed (README
"Functions"). Deviations from the decisions: (3) a signature and a documentation link exist where the source has them
(the probed engines give argument counts, not types; some functions have no documentation page); descriptions follow
as curated additions. (2) Parameter types are the engine's own; the pseudo-type set is not introduced (PostgreSQL's
own pseudo-types such as anyelement appear as they are). (5) System procedures and schema-qualified system functions
are deferred to `lexical.system-objects`. No `category` and no `syntax` field: constructs with their own syntax are
listed without signature where the engine documents them as functions.

Constructs and forms 2026-12-17: the proposed `syntax` field became curated `forms` (README "Functions", "Forms"):
the argument syntax as text with typed parameters, parsed into parts for the bundle, each with an example run on the
servers; grammar that looks like a call but is no listed function is a curated `construct`. Signature help names the
parameters that fit at the cursor and completion takes their slots (type, keyword with its values, new name).

Descriptions 2026-12-17: one sentence in our own words for every documented function of every engine
(`functions/<engine>.yaml`); names without documentation stay without one. `lexical.functions` is done.

## Open questions

1. Overloads in PostgreSQL run into thousands of `pg_proc` rows (operators' support functions, internal ones). List
   all, or only documented ones (the reference pages) with the rest as `internal: true`?
2. Which pseudo-types, and is a parameter type a free string per engine or mapped to the categories?
3. Descriptions for seven engines are a large writing effort. Required for every function, or optional with
   completion showing the signature and link only?
4. Window functions that are aggregates with `OVER` (most aggregates) vs. window-only ones (`row_number`): one `kind`
   or a list?
5. Do user-callable system procedures (`sp_*`, `CALL sys.*`) belong here (`kind: procedure`) or in
   `lexical.system-objects`?
6. One file per tested version (like keywords) duplicates a lot; per engine with `since` / `until` on each entry is
   smaller but needs a bisected boundary for every function. Generated per version, merged into ranges at build?

## Alternatives

- **Names only** (the original `lexical.functions` scope): enough for highlighting, not for signature help; the
  signatures would have to come later in a second format change.
- **Signatures from the server at run time** (the client queries `pg_proc`): works for PostgreSQL and SQL Server
  only; MySQL, MariaDB, Manticore and Sphinx have no catalogue of built-ins, and libdbspec's model is no server
  access.
