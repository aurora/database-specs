# Design notes

database-specs has no ADRs. A design note records a proposed change to what the bundle can express
(`schemas/`, `BUNDLE-FORMAT.md`) or to the project's scope, before any data is collected for it: the shape of the
data, how it is checked on the servers, and the open questions. The owner decides; the note then gets the status
`Accepted` (with the decisions written into it) or `Rejected`, and the work starts from the `roadmap.yaml` items it
names. Handover notes about finished work stay in `docs/handover/`.

Each note: `Status` (Proposed / Accepted / Rejected / Superseded by ...), `Date`, `Deciders`, `Requested by`,
`Roadmap items`; then Context, Proposed shape, How it is checked, Format and scope impact, Open questions,
Alternatives.

| Note | Status | Roadmap items | libdbspec step |
|---|---|---|---|
| [Lexical data for editors](2026-12-13-lexical-data-for-editors.md) | Accepted | `lexical.split-corpus`, `lexical.client-commands`, `lexical.setting-changes`, `lexical.token-classes` | 1, 2 |
| [Function and data type catalogue](2026-12-13-function-and-type-catalogue.md) | Accepted | `lexical.functions`, `lexical.data-types` | 2, 2a |
| [Context rules](2026-12-13-context-rules.md) | Accepted | `lexical.highlight-context`, `lexical.completion-context`, `lexical.completion-corpus` | 2, 2a |
| [Errors and statement classification](2026-12-13-errors-and-statement-classification.md) | Accepted | `errors.location-patterns`, `errors.catalogue`, `syntax.statement-classification` | 3 |
| [Grammar coverage, diagnostics and identifier roles](2026-12-13-grammar-coverage-diagnostics-and-identifier-roles.md) | Accepted | `syntax.grammar-coverage`, `syntax.matcher-diagnostics`, `syntax.identifier-roles`, `query.expressions` | 4 |
| [Connection parameters, authentication and TLS](2026-12-29-connection-parameters.md) | Accepted | `connection-parameters` | 14 |
| [System objects](2026-12-31-system-objects.md) | Accepted | `lexical.system-objects` | 2a |

## Common background

The first five come from libdbspec (the Rust library with a C ABI over `dist/db-specs.json`), whose first consumer is
QueryMole's SQL editor. libdbspec keeps no engine knowledge in code: each request here is data plus a Python
reference in database-specs first, tested on the real servers, and libdbspec implements against that reference with
generated fixtures. The requests and their order are in libdbspec's `docs/roadmap.md` ("What database-specs needs to
collect") and `docs/libdbspec-requests.md`; completion is split by libdbspec ADR-0004 (the library answers the
context at an offset and the spec candidates, the client owns the schema).

Rules all of them follow, from libdbspec and from this project:

- **Unknown is not wrong.** Where the data says nothing, a consumer answers unknown; data may never let it report an
  error it cannot prove.
- **Observe before asserting**: every fact is checked on the servers or marked `evidence: unverified`.
- **No vendor prose**: descriptions in our own words, with a link to the source.
- **Positions** are UTF-8 byte offsets, as in `show tokens` / `show split --json`.

## Open question common to all notes

`schemas/roadmap.schema.json` allows the kinds `capability`, `query`, `operation`, `syntax`, `engine`, `protocol`,
`lexical`. The new areas were filed under the nearest one (errors under `protocol`, the context rules and catalogues
under `lexical`, coverage and classification under `syntax`). Should the roadmap get kinds for them (`errors`,
`catalogue`, `corpus`), so COVERAGE.md can group them and `validate` can report finished items, as it does for
`syntax` / `query` / ...?

**Decided (2026-12-14):** yes. `errors`, `catalogue` and `corpus` become roadmap kinds, each added to
`schemas/roadmap.schema.json` with the first item that uses it.
