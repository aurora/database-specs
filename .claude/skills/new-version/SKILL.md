---
name: new-version
description: Add a new server version of an engine that already has specs (a new MySQL / MariaDB / PostgreSQL / SQL Server / SQLite / Manticore / Sphinx release) end to end - target, generated lists, inventory diff, scope classification, spec updates for everything new, version boundaries, tests, then an independent audit whose findings are worked in. Use when the user asks to add, support or take in a new engine version, e.g. "/new-version postgresql 19" or "/new-version mariadb 12.4.1".
argument-hint: <engine> <version>
---

# New engine version, end to end

Engine and version: **$ARGUMENTS** (if one is missing, ask). The goal is the complete result, not a
skeleton: every new item of the release classified, everything a database client needs described in
specs, every boundary the release introduces recorded, all tests green, and an independent audit
worked in. Ask the user only at the stop points listed under "Stop and ask".

Read CLAUDE.md first; its rules apply to every step (observe before asserting, never weaken a test,
`unknown` is not `unsupported`, no vendor prose, portable regexes). The README sections named below
are the reference for each step - read them, do not work from memory.

## Working rules

- **Work packages and commits.** Each phase below ends with `uv run dbspecs validate` green and a
  commit (no push). A phase that leaves a failing test is not finished: fix it or document the gap.
- **Long runs in the background.** `dbspecs test` runs take minutes to a quarter of an hour; start them
  with `run_in_background` and keep working on things that do not depend on them. Never two `test` runs
  on this checkout at once (README, "Testing"); use `-j 4` instead.
- **Notes file.** Keep `dist/new-version/<engine>-<version>.md` up to date as you go: the release
  facts, the diff summary, every decision (classification, range, bisect result) with its evidence,
  open questions. It is the state to resume from after an interruption or a context summary, and the
  base of the final report.
- **Start clean.** If `git status` shows uncommitted changes that are not from this task, stop and ask
  whether to commit them first or work around them; never commit someone else's half-finished work
  under this task's message.

## Phase 1 - the release and its target

1. Find out what the release is: version text the server reports, release date, series, and the
   series' release model (LTS, innovation / short-term, rolling, PostgreSQL major, SQL Server CU). Use
   the vendor's release notes and endoflife.date; note the URLs.
2. Check that the container image exists (`podman pull` / `docker pull` the tag). No image: say so,
   stop and ask (a `build:` image under `tests/images/` is a bigger change).
3. Decide the target's place (README, "Boundary targets and staging"):
   - a new series: GA target, full suite; an `X.Y` latest tag target if the engine uses those;
   - a point release of a known series: newest of the series = full suite. The target that was the
     newest before becomes `role: boundary` if it is a point release that pins a boundary, or is removed
     if it pins none (check which specs name its version with `grep -rn '<version>'`);
   - tier: the newest supported releases are default tier, older ones `tier: extended`. Follow the
     neighbouring entries of the same engine.
4. Edit `tests/targets.yaml`. For a new series, add it to `versions:` in `engines/<engine>.yaml`
   (kind, released, eol; dates from the sources found in step 1).
5. Detection: run `uv run dbspecs test --target <id> --only ident`. A new version text that the
   `version_pattern` or the protocol's `detection_order` does not handle is fixed in the engine file
   (README, "Engine detection").

Commit: "<Engine> <version> target".

## Phase 2 - generated lists

Generate everything that is generated for this engine, for the new target only:

```bash
uv run dbspecs inventory --target <id> --extended
uv run dbspecs keywords --target <id> --extended
uv run dbspecs types --target <id> --extended
uv run dbspecs functions --target <id> --extended
uv run dbspecs objects --target <id> --extended
uv run dbspecs error-codes --target <id> --extended
```

Not every generator supports every engine; a command that reports nothing to do for the engine is
fine, one that fails is a problem to solve (often a source tag or file layout that changed upstream -
fix the generator in `tooling/dbspecs/`, then follow README, "What to run after a change" for that
module). Read each new file briefly: an empty or tiny list compared with the previous version means
the generator missed something.

Commit: "<Engine> <version>: generated lists and inventory".

## Phase 3 - what is new

1. Diff against the previous inventoried version of the engine:
   `uv run dbspecs inventory-diff <engine> <previous> <version>` and again with `--all` (docs items).
   For a new series also diff against the GA of the previous series if it differs from "previous".
2. Diff the generated lists the same way (`git diff --no-index` of keywords, types, functions,
   error lists between the two versions): new reserved words, new types or spellings, new and removed
   functions, new error codes.
3. Read the vendor's release notes for the version (and every release since the previous target) and
   list the client-relevant changes the diffs cannot show: behaviour, defaults, catalog / information
   schema columns, wire protocol, error texts, removed features.
4. Write the combined list to the notes file, grouped: added / removed / changed, each item with the
   spec it belongs to (find it with `uv run dbspecs show list` and the scope rules) or "new area".

## Phase 4 - scope classification

`uv run dbspecs validate` now fails on every unclassified inventory item. Classify each one in
`scope/<engine>.yaml` (first matching rule wins; extend an existing rule's `match` where the item
belongs to it, rather than adding near-duplicate rules):

- `covered` only when a spec describes the form (it will, after phase 5 - classify and describe
  together, or classify after the spec change);
- `planned` with a `roadmap` item for a new area that gets its own spec (add the item to
  `roadmap.yaml`);
- `open` only with a reason that says what is unknown;
- `out-of-scope` only for a reason that already appears in the file for comparable items. A new kind of
  out-of-scope reason is a stop point (see below).

Removed items: the rules that matched them still match older versions; check that every spec whose
form disappeared gets an `until` (phase 5).

## Phase 5 - specs for everything new

Work the list from phase 3 spec by spec; one commit per spec or per small group of related specs.
For each item:

- **Existing syntax spec**: add the form to `syntax/<area>/<name>/<engine>.ebnf` with `/* @since <version> */`
  (or `@until` for removed forms), add valid examples for the new form and invalid examples for the
  version before, with `expect` ranges. Run the examples against the new target and the previous one
  before declaring them (observe before asserting).
- **Existing capability**: probe it on the new target; change `support` ranges where the release changes
  it.
- **Queries**: if a catalog view changed, check the variant still returns the contract's columns on the
  new target; add a new variant (`.sql` with a version range) where the old one no longer works or
  misses data. A gap that cannot be closed goes in `gaps` with the reason.
- **Operations**: same, tested by effect (CLAUDE.md, "Operations are tested by their effect").
- **Lexical / keywords**: new reserved words come in with the keyword list; new literal forms, operators
  or comment forms go in `lexical/<dialect>.yaml` with a version range, plus a `tests/highlight/` or
  `tests/split/` case.
- **Types / functions**: curated additions in `types/<engine>.yaml` / `functions/<engine>.yaml` where
  the generated list alone is not enough (README, "Data types", "Functions"); regenerate afterwards.
- **Errors / statements**: new statements get a classification in `statements/<engine>.yaml` with a
  `tests/statements/` entry; new error codes that need location rules or a class get them in
  `errors/<engine>.yaml` with a `tests/errors/` or `tests/error-classes/` case.
- **New area** that a database client needs (object tree, table editor, query editor, completion, AI
  SQL generation): write the spec, unless it is large enough to be its own piece of work - then a
  roadmap item and a `planned` scope rule, listed in the final report.

After each spec change run `validate` and the selection README, "What to run after a change" names for
it, on the new target and the previous target of the engine at least (`--target`), and on all targets
(`--extended -j 4`) when you added or removed syntax examples.

## Phase 6 - boundaries

1. For every `since` / `until` you wrote, the boundary must be the first version observed with
   (without) the feature. Apply the bisect depth of README, "Boundary targets and staging":
   LTS series fully; short-lived series GA + last release only, with an "observed X without, Y with"
   note; PostgreSQL minors and SQL Server CUs not at all.
2. Find grammar boundaries offline first: inventory the candidate point releases
   (`dbspecs inventory` for a temporary target, or the source tags) and `inventory-diff` between them;
   start containers only to confirm the candidate and for behaviour.
3. Every boundary version that is pinned becomes a permanent `role: boundary` target; run
   `uv run dbspecs test --extended -j 4 --target <engine>` afterwards (boundary selections change).

Commit: "<Engine> <version>: boundaries ...".

## Phase 7 - full verification

1. `uv run dbspecs test --target <new id> --full` (everything on the new target).
2. `uv run dbspecs test --extended -j 4 --target <engine>` (all targets of the engine: the new ranges
   must hold on the old versions too).
3. Every failure: the spec or its range is wrong - fix it (CLAUDE.md, "Never weaken a test"). A test
   that fails for an infrastructure reason (slow start, memory) is rerun alone before you touch a spec.
4. `uv run dbspecs coverage`; check the engine's column in COVERAGE.md for new gaps compared with the
   previous version.

Commit: "COVERAGE.md after <Engine> <version>".

## Phase 8 - independent audit, worked in

1. Run the `audit-inventory` skill for the engine (it runs in a fresh context and writes
   `dist/audit/<engine>-<version>.md`). Do not pass it your conclusions; it must check them.
2. Work in every finding: fix inventory blind spots (generator or scope), misclassifications, covered
   rules whose spec does not describe the form, stale open / planned entries. For a finding you
   disagree with, check it against the source it names; if it does not hold, write down why in the
   notes file instead of changing anything.
3. Run phase 7's checks for what you changed, commit, and run the audit again. Stop when an audit
   round brings no new actionable finding, or after three rounds (report what remains).

## Stop and ask

Stop, explain, and wait for the user at:

- a change to `schemas/` or the bundle layout (`BUNDLE-FORMAT.md`, `FORMAT_VERSION`): consumer interface;
- a new kind of out-of-scope reason, or classifying more than a handful of items out-of-scope at once;
- a test that cannot be made green without changing its expectation, after the spec and range are
  ruled out - record it in `gaps` / a note first, then ask;
- no container image, or a generator that needs a new source (a repository or file the tooling does
  not know yet);
- changes to targets or specs of other engines (except shared files such as a protocol's
  `detection_order`).

Everything else: decide, record the reason in the notes file, continue.

## Final report

Finish the notes file with: what the release added / removed for a client, specs changed (ids),
new roadmap items, boundaries pinned and targets added, remaining open items and gaps, audit rounds
and their result, commits made. In the chat give the path of the notes file and the three things the
user most needs to know (decisions made on their behalf, remaining gaps, anything to look at).
