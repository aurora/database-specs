---
name: next-gap
description: Close the next gap of one engine - picks one work package from COVERAGE.md (missing / not researched / partly cells), scope/<engine>.yaml (open and planned items) or roadmap.yaml, writes or extends the spec after checking the real server, tests it and commits. One package per run, so it can run repeatedly with /loop ("/loop /next-gap duckdb"). Use when the user asks to fill gaps, continue an engine's coverage, or work through the open items of an engine.
argument-hint: <engine> [area or spec id]
---

# Next gap of an engine (one work package per run)

Engine: **first word of $ARGUMENTS** (if empty, ask). An optional second word narrows the choice to an
area or spec id (`syntax`, `introspection`, `ddl.create-index`, ...).

Each run does exactly one work package: choose it, do it completely (spec + tests green + commit), report.
The repository is the work queue and the state; nothing has to be remembered between runs. Read CLAUDE.md
first - its rules apply to every step (observe before asserting, never weaken a test, `unknown` is not
`unsupported`, no vendor prose, portable regexes). The README sections named below are the reference.

## 0. Preconditions

- `git status`: uncommitted changes that are not from an earlier run of this skill are someone else's
  work. Do not touch or commit those files; if the package you would pick needs them, pick another one,
  and if every candidate does, stop and say so.
- Do not run while another `dbspecs test` runs on this checkout (README, "Testing": both write the same
  files). If one is running, stop and say so.
- `uv run dbspecs validate` must be green before you start. If it is not, fixing that is the package.

## 1. Choose the package

Refresh the queue with `uv run dbspecs coverage`, then take the first candidate in this order (within one
group: the spec most other specs or features depend on first - lexical before syntax, list-tables before
list-columns; then roadmap priority high > medium > low):

1. a failing result of the engine (❌ in COVERAGE.md, or failures in `dist/verification/<target>.json`);
2. a cell ⬜ missing or ❓ not researched in the engine's column (Capabilities, Queries, Operations,
   Syntax, Protocol, Engine, Keywords sections);
3. a cell ◐ partly where a supported version has no variant / no tested target, or 📄 documented where
   a test is possible;
4. `open` rules in `scope/<engine>.yaml` (the "open and planned" lists of COVERAGE.md's Inventory
   section), grouped by the spec they would belong to;
5. `planned` rules of the engine whose roadmap item exists in `roadmap.yaml`, and roadmap items whose
   `engines` include the engine (or have none), by priority;
6. tests without spec changes: split / highlight / completion / errors / statements cases for lexical
   entries, context rules or statement classes of the engine that no test covers yet (no command lists
   them: compare the entries of `lexical/<dialect>.yaml`, `context/<dialect>.yaml` and
   `statements/<engine>.yaml` with what the files under `tests/` exercise).

Skip a candidate that a `gaps` entry or a note already explains as not closable (no image for the
version, feature needs an external service), unless something changed. If nothing is left, report
"no gaps left for <engine>" with the counts from the Summary table, and if this run was started by
/loop, end the loop.

A package is one spec (or one test file, or one group of scope items belonging to one spec). If the
candidate is a whole new area that is larger than about one spec, do its first spec only and leave the
rest as roadmap items.

Say in one line which package you took and why it came first.

## 2. Research

- Look at the engine's inventory items for the area (`grep` in `inventory/<engine>/<latest>.yaml`) and the
  manual pages they or the `docs:` items point to. Completeness comes from the inventory, not from memory.
- Look at how the same spec is written for the other engines (`uv run dbspecs show <kind> <id> -e <other>
  -v <version>`) and follow its structure.
- Observe before asserting: run the statements / queries against the real servers (a scratch container of
  a target image, or `dbspecs show query ... --rows` with raw rows you fetched) and look at the raw output,
  on the newest and the oldest supported target at least.

## 3. Do the work

What "done" means per kind (README, "Conventions", "Queries and templates" and the section of the kind):

- **Capability**: `support` per version range with sources, plus an executable probe; `unsupported` only
  when probed or documented.
- **Query**: a variant `.sql` per version range that returns exactly the contract's columns with the
  declared types / nullability / enums; `transform` / `inline_parameters` / `extra_columns` where the
  engine has no catalog views; result notes for engine differences; a test case in `tests/cases/` that
  runs it. A version that cannot be served goes in `gaps` with the reason. No such data at all:
  `not_applicable` in the contract.
- **Operation**: templates per version range, tested by effect in a test case; DDL-returning operations
  with a `roundtrip` step.
- **Syntax**: `<engine>.ebnf` covering every inventory form of the statement (version annotations for
  forms that come or go), examples with `expect` per engine / version range, valid and invalid ones.
  No such statement: `status: unsupported` with evidence.
- **Lexical / context / statements / errors / types / functions**: the engine file plus the test files
  that exercise every new entry (README sections "Highlighting", "Statement classification", "Server
  errors", "Data types", "Functions").
- Then move the matching scope rules to `covered` with the spec id, and remove a finished roadmap item.

## 4. Verify

1. `uv run dbspecs validate`.
2. The selection README, "What to run after a change" names for what you changed, on all targets of the
   engine: `uv run dbspecs test --extended -j 4 --target <engine> --only ...`; on all targets when you
   added or removed syntax examples of a spec other engines have too, or changed a shared file (protocol,
   tooling). Long runs go in the background.
3. A failure means the spec or its range is wrong: fix it, never the expectation alone. An infrastructure
   failure (slow start, memory) is rerun alone first.
4. `uv run dbspecs coverage` and check that the cell changed as intended and nothing else got worse.

## 5. Commit and report

Commit the package (no push), message in the repository's style ("Syntax: ddl.create-index, DuckDB",
"Query: introspection.list-columns, DuckDB variant", ...).

Report in three lines: what was done, the test result, what the next candidate is. Stop at a stop point
instead of committing when the package needs:

- a change to `schemas/` or the bundle layout (`BUNDLE-FORMAT.md`, `FORMAT_VERSION`);
- a new kind of out-of-scope reason, or classifying several items out-of-scope;
- a test that cannot be made green without changing its expectation after the spec and range are ruled
  out (record the gap first);
- changes to another engine's specs beyond adding this engine to a shared spec.

In a /loop run, a stop point ends the loop with the question to the user.
