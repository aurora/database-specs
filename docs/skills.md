# Working with the Claude Code skills

The repository ships four [Claude Code](https://claude.com/claude-code) skills in `.claude/skills/`. They
automate the recurring kinds of work on the specs: a new version of a known engine, a completely new
engine, closing gaps one at a time, and an independent completeness review. They follow the rules in
[CLAUDE.md](../CLAUDE.md) and the reference in [README.md](../README.md); this page explains when to use
which and what to expect.

| Skill | Use it for | Runs |
|---|---|---|
| `/new-version <engine> <version>` | a new release of an engine that already has specs | in your session, phase by phase |
| `/new-engine <engine>` | an engine the repository does not know yet | in your session, then drives `/next-gap` in a loop |
| `/next-gap <engine> [area]` | the next missing piece of one engine | one work package per run; repeat it with `/loop` |
| `/audit-inventory <engine>` | an independent check of inventory and scope against the manual and the server | in a fresh context; writes a report only |

## Before you start

- Claude Code started in the repository root (the skills and CLAUDE.md are picked up from there).
- `uv` and Docker or Podman, as for `dbspecs test`. SQL Server targets need about 2 GB of memory each.
- A clean working tree. The skills commit after every finished step (they never push); they stop and ask
  when they find uncommitted changes that are not their own.
- One skill run per checkout at a time. Two `dbspecs test` runs on one checkout overwrite each other's
  results (README, "Testing"). To work on two engines in parallel, use a separate git worktree for each.

## Common behaviour

**The repository is the state.** Nothing has to be remembered between sessions: COVERAGE.md, the scope
files, `roadmap.yaml`, the `gaps` of the queries and the audit reports say what is left. `/new-version`
and `/new-engine` also keep a notes file (`dist/new-version/<engine>-<version>.md`,
`dist/new-engine/<engine>.md`) with every decision and its evidence. It is what they resume from after
an interruption and the base of their final report. `dist/` is not committed, so the notes stay on the
machine that ran the skill.

**Every step is verified.** A step ends with `dbspecs validate` green, the test selection README, "What
to run after a change" names for the files it changed, and a commit. A failing test means the spec or its
version range is wrong; the skills fix the spec and never just the expectation.

**Stop points.** The skills decide on their own and record why, except for decisions that belong to you.
They stop and ask before:

- a change to `schemas/` or the bundle layout, which consumers see (`BUNDLE-FORMAT.md`, `FORMAT_VERSION`);
- a new kind of out-of-scope reason, or classifying many items out-of-scope at once;
- giving up on a test that cannot be made green without changing its expectation;
- changes to other engines' specs, and (`/new-engine`) refactoring shared tooling;
- a missing container image or a source the generators do not know.

Answer in the session, and the skill continues where it stopped.

## `/new-version`: a new release

```text
/new-version postgresql 19
/new-version mariadb 12.4.1
```

What happens, with a commit after each phase:

1. **Release and target.** The skill finds out what the release is (series, release model, dates), checks
   the image, and puts the target in `tests/targets.yaml` where README, "Boundary targets and staging"
   says it belongs: full suite or `role: boundary`, default or `tier: extended`. If the release replaces
   the newest point release of its series, that one becomes a boundary target or is removed. A new series
   is added to `engines/<engine>.yaml`.
2. **Generated lists.** Inventory, keywords, types, functions and error codes for the new target.
3. **What is new.** `inventory-diff` against the previous version, the diffs of the generated lists, and
   the release notes for changes the diffs cannot show (defaults, catalog columns, error texts).
4. **Scope.** Every new inventory item gets a classification; removed items lead to `until` ranges.
5. **Specs.** Every client-relevant change goes into the specs: grammar forms with `@since`, examples,
   capability ranges, query variants, lexical entries, statement classes, error rules. A whole new area
   becomes a new spec, or a roadmap item if it is a piece of work of its own.
6. **Boundaries.** Each new `since` / `until` is pinned to the first version observed, as deep as the
   engine's release model asks for, offline from source-tag inventories first.
7. **Full verification** on the new target and on all targets of the engine.
8. **Audit.** `/audit-inventory` runs, the findings are worked in, and the audit repeats until a round
   finds nothing new (at most three rounds).

Duration: a PostgreSQL minor or SQL Server CU is mostly machine time. A new major version with hundreds
of new grammar items takes several hours to a day, most of it in phases 5 and 6.

## `/new-engine`: an engine that is not there yet

```text
/new-engine duckdb
```

This is the largest job, measured in many work packages rather than one session. The skill does the
groundwork itself and then hands over to `/next-gap`:

1. **Research, without writing files**: how a client connects (existing wire protocol, own protocol,
   embedded), release lines and images, where grammar, keywords, functions and error codes come from, and
   what the bundle cannot express yet. **It stops here** and shows you the summary; you approve any schema
   change at this point.
2. Engine file, targets and the connection (server entry or embedded worker, `detection_order` on a
   shared protocol).
3. The generators learn the engine; inventory and generated lists are created.
4. The engine-wide files with their tests: lexical, context, types, functions, statements, errors,
   completion.
5. A first scope file that classifies the whole inventory, mostly as `open` grouped by the future spec.
6. `/loop /next-gap <engine>` until no gaps are left, with an audit round after each finished area.
7. Older release lines and version boundaries.
8. Final audit rounds, worked in.
9. Full test run, coverage, build, and the engine added where the documentation lists the engines.

You can stop at any time (interrupt the session or the loop) and continue later with `/next-gap <engine>`
or `/loop /next-gap <engine>`: the work queue is in the repository.

## `/next-gap`: one gap at a time

```text
/next-gap manticore
/next-gap sqlite syntax
/next-gap mysql introspection.list-triggers
/loop /next-gap manticore
```

Each run picks one package, in this order: a failing result (❌), a missing or not researched cell in the
engine's COVERAGE.md column (⬜ / ❓), a partly or only documented cell (◐ / 📄), `open` scope items,
`planned` items and roadmap items by priority, then missing test cases for lexical entries, context rules
and statement classes. The optional second argument narrows the choice to an area or a spec id.

The run checks the real servers before it writes anything, writes or extends the spec, runs the tests,
updates COVERAGE.md and commits. It reports what it did and what the next candidate is. With `/loop` it
keeps going on its own until nothing is left or it reaches a stop point; the loop then ends with the
question to you.

It works for every engine, not only new ones. Use it to close the remaining ⬜ cells of an existing
engine, or to work through the roadmap.

## `/audit-inventory`: an independent review

```text
/audit-inventory sqlserver
```

A fresh agent that has not seen the session that wrote the specs checks the inventory and the scope
against the manual and, where possible, the server. It looks for items the inventory misses (names
resolved in C++ tables, options, statement variants only shown in examples), `covered` rules whose spec
does not describe the form, doubtful out-of-scope reasons and stale open / planned entries. It changes
nothing and writes `dist/audit/<engine>-<version>.md` with proposed scope changes.

`/new-version` and `/new-engine` run it themselves and work in the findings. Run it on its own after
larger manual changes, or to have the findings in a report without acting on them.

## Typical sessions

**A PostgreSQL major release came out.** `/new-version postgresql 19`, answer any stop point, and read
the final report at the end (path in the chat). Check the three points it names: decisions made on your
behalf, remaining gaps, anything to look at.

**Coverage of an engine has gaps.** `/loop /next-gap sphinx`. Watch the commits arrive, or come back
later; `git log` and COVERAGE.md show the progress.

**A new engine.** `/new-engine duckdb`, discuss the research summary and the schema questions, then let
it run. Expect to come back to it several times. Each time, `/loop /next-gap duckdb` continues where it
stopped.

**After the skill is done.** Review the commits (`git log`, the diff per commit) before you push; the
skills never push.
