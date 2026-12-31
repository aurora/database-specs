---
name: new-engine
description: Add a completely new SQL engine (DuckDB, TiDB, CockroachDB, ...) end to end - research, engine file and test targets, tooling (server or embedded worker, inventory sources, generated lists), lexical and the engine-wide files, a full scope classification, then every spec of the repository for the engine via /next-gap in a loop, older versions and boundaries, and independent audit rounds that are worked in. Use when the user asks to add, support or onboard a new database engine, e.g. "/new-engine duckdb". For a new version of an engine that already exists, use new-version.
argument-hint: <engine>
---

# New engine, end to end

Engine: **$ARGUMENTS** (if empty, ask). The goal is the complete result: the engine has a column in
COVERAGE.md without ⬜ / ❓ cells, its whole inventory is classified, every supported release line has a
target, and independent audits found nothing left to work in. That is many work packages; this skill
lays the groundwork itself and then drives `next-gap` in a loop. Ask the user only at the stop points.

Read CLAUDE.md and README first (at least "Layout", "Conventions", "Testing", and the sections named
below); their rules apply to every step. Use SQLite (embedded) or the closest server engine (same wire
protocol, same parser lineage) as the model for every file you create: copy its structure, never its
facts. `extends` is lineage only - nothing is inherited, every file is the new engine's own.

## Working rules

- Each phase ends with `uv run dbspecs validate` green and at least one commit (no push).
- Long `dbspecs test` runs go in the background; never two on this checkout at once.
- Keep `dist/new-engine/<engine>.md` as the notes file: release model, sources, decisions with evidence,
  open questions, phase reached. It is the state to resume from after an interruption.
- Start clean: uncommitted changes that are not from this task are a reason to stop and ask.

## Phase 1 - research (no files yet)

Write to the notes file:

- how a client reaches the engine: own wire protocol, an existing one (`protocols/`: mysql, postgresql,
  tds, ...) or embedded library; how it reports its version; how to tell it apart from other engines on
  the same protocol (README, "Engine detection");
- release model and the release lines in real use (endoflife.date, vendor pages); which have container
  images (or, embedded: a Python package / library per version);
- where its grammar and keyword lists live in its sources (yacc / bison / Lemon / ANTLR / hand-written
  parser; tags per release), which catalog functions or views list keywords, functions, types,
  settings, and where error codes are defined;
- what in the bundle might not fit this engine (no numeric error codes, no schemas, ...). Check the
  schemas in `schemas/` for each.

Stop point: show the user the research summary and the list of bundle mismatches, and wait. Changes to
`schemas/` need their approval (consumer interface, `BUNDLE-FORMAT.md`, possibly `FORMAT_VERSION`).

## Phase 2 - engine file, targets, connection

1. `engines/<engine>.yaml`: identification (version query, portable `version_pattern`), protocols as
   profiles, versions per release line with sources, documentation links. Unverified facts carry
   `sources: [{ evidence: unverified }]`.
2. `tests/targets.yaml`: the newest release of every supported line as full-suite targets; the oldest
   line still in real use as `tier: extended`. No official image: a `build: tests/images/<dir>`
   Dockerfile from the vendor's release files with pinned checksums.
3. Connection in `tooling/dbspecs/servers.py`: a server engine on a known protocol needs its entry
   (driver, port, readiness, error info); an embedded engine gets a worker like `sqlite_worker.py`.
   A shared protocol: add the engine to `detection_order` in `protocols/<protocol>.yaml`.
4. `uv run dbspecs test --extended --target <engine> --only ident --only protocol` must pass, and the
   detection results of every other engine on that protocol too (`--only ident` on all targets).

Commit: "<Engine>: engine file, targets, connection".

## Phase 3 - generated lists and inventory

Teach every generator the engine, following the existing per-engine branches: `inventory.py` (parser
sources at the release tag, function / type / setting catalogs, manual index as `docs:` items),
`keywords.py`, `types.py`, `functions.py`, `errorcodes.py`, plus `coverage.py` / `cli.py` where they
list engines. Then:

```bash
uv run dbspecs inventory --target <engine> --extended
uv run dbspecs keywords --target <engine> --extended
uv run dbspecs types --target <engine> --extended
uv run dbspecs functions --target <engine> --extended
uv run dbspecs objects --target <engine> --extended
uv run dbspecs error-codes --target <engine> --extended
```

Check each generated file for plausibility (sizes compared with similar engines, a sample of entries
against the manual). Tooling changes need the run README, "What to run after a change" names for the
module - for runner / servers / build that is a full `test --extended -j 4`, so batch the tooling
changes before you run it.

Commit: "<Engine>: generators and generated lists".

## Phase 4 - the engine-wide files

In this order, each with its tests (README sections in parentheses):

1. `lexical/<dialect>.yaml` and `context/<dialect>.yaml` ("Lexing and splitting", "Highlighting"),
   with `tests/split/` and `tests/highlight/` cases that cover every entry and context rule;
2. `types/<engine>.yaml` ("Data types"), then regenerate the type list;
3. `functions/<engine>.yaml` for curated additions ("Functions");
4. `statements/<engine>.yaml` with `tests/statements/` ("Statement classification");
5. `errors/<engine>.yaml` with `tests/errors/` and `tests/error-classes/` ("Server errors", "Error
   catalogue and classes");
6. `tests/completion/` cases ("Completion") and `tests/diagnostics/` cases ("Syntax diagnostics").

Observe before asserting: every expectation comes from running it on the targets. Commit per file.

## Phase 5 - scope draft

Create `scope/<engine>.yaml` so that `validate` passes: every inventory item classified. At this point
most items are `open` (reason: "spec not written yet for <engine>") or `planned` (existing roadmap item).
Classify `covered` only where phase 4 already describes the item; `out-of-scope` only with reasons used
for comparable items of other engines - a new kind of reason is a stop point. Group the rules by the spec
they will belong to, so that next-gap can take them group by group.

Commit: "<Engine>: scope classification (draft)".

## Phase 6 - every spec, via next-gap

Run `/loop /next-gap <engine>` (invoke the `loop` skill with that argument). Each iteration does one
package: a cell of the engine's COVERAGE.md column, a group of open scope items or a roadmap item, with
server checks, tests and a commit. The loop ends when next-gap reports no gaps left or reaches a stop
point; answer or relay the stop point, then continue the loop.

Order hint for the first iterations (next-gap's own ordering already puts dependencies first):
introspection queries (list-schemas, list-tables, list-columns, ...), then DDL and DML syntax, then
operations, then capabilities, then the rest.

After each finished area (all introspection queries, all DDL syntax, ...) run one audit round (phase 8,
steps 1-3) before the loop continues; findings caught early are cheaper than at the end.

## Phase 7 - older versions and boundaries

With the newest lines complete, add the older release lines in real use as `tier: extended` targets and
run `uv run dbspecs test --extended -j 4 --target <engine>`. Every failure becomes a version range,
found offline first (`inventory-diff` between source-tag inventories), confirmed with images, at the
bisect depth of README, "Boundary targets and staging" for the engine's release model. Boundary
versions stay as `role: boundary` targets.

Commit per boundary or release line.

## Phase 8 - independent audits, worked in

1. Run the `audit-inventory` skill for the engine (fresh context; writes `dist/audit/<engine>-<version>.md`).
   Do not pass it your conclusions.
2. Work in every finding: inventory blind spots (generator or scope), misclassified items, covered rules
   whose spec does not describe the form, stale open / planned entries. A finding that does not hold
   against its source: write down why in the notes file instead of changing anything.
3. Verify what you changed (README, "What to run after a change"), commit.
4. Repeat until a round brings no new actionable finding, at most three rounds at the end.

## Phase 9 - wrap up

- Mention the engine where the repository lists its engines (CLAUDE.md first paragraph, README
  "Status" / "Layout" where engines are enumerated).
- Full run: `uv run dbspecs test --extended -j 4`, then `uv run dbspecs coverage`, `uv run dbspecs build`.
- Finish the notes file: what is covered, remaining `open` / `planned` items and `gaps` with reasons,
  schema changes made (with their `BUNDLE-FORMAT.md` entries), targets, audit rounds, commits.
- In the chat: the path of the notes file and the three things the user most needs to know.

## Stop and ask

- end of phase 1 (research summary, bundle mismatches);
- any change to `schemas/` or the bundle layout;
- a new kind of out-of-scope reason, or many items out-of-scope at once;
- a test that cannot be made green without changing its expectation after spec and range are ruled out;
- a refactoring of shared tooling beyond adding the engine's branches (for example, an adapter interface
  per engine): propose it, do not do it within this task;
- changes to other engines' specs beyond adding the new engine to shared specs and to `detection_order`.

Everything else: decide, record the reason in the notes file, continue.
