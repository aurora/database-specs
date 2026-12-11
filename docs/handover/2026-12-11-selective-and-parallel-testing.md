# Handover: selective and parallel testing

- Date: 2026-12-11
- Commits: `032d71f` (Speed up dbspecs test: --only, -j and a faster validate), and the commit that adds this note
- For: sessions that change database-specs from another project (for example `../libdbspec`)

## Why

A full `uv run dbspecs test --extended` covers 63 targets one after another and took more than an hour. Two
sessions once ran it at the same time on this checkout. Both wrote the same result files and slowed each other
down. Most changes touch one spec, so a full run is rarely needed.

## How to test from now on

The reference is the README section "Testing". In short:

1. `uv run dbspecs validate` after every change. `test` skips this step when nothing changed since the last
   successful `validate`.
2. Test only what changed, on all targets, several at a time:

   ```bash
   uv run dbspecs test --extended -j 4 --only ident                              # engine detection, version_pattern
   uv run dbspecs test --extended -j 4 --only protocol --target mysql            # type codes / flags
   uv run dbspecs test --extended -j 4 --only query:introspection.list-columns   # test cases that use this query
   uv run dbspecs test --extended -j 4 --only syntax:dml.update                  # one syntax spec
   ```

   The README table "What to run after a change" lists which selection fits which file.
3. Run the full test (`uv run dbspecs test --extended -j 4`) only after changes to `tooling/` or `schemas/`.

## What changed in the tool

| Option | Meaning |
|---|---|
| `--only KIND[:ID]` | Repeatable `fnmatch` patterns: `probe:` (alias `capability:`), `test:`, `syntax:`, `query:` / `operation:` (the test cases that use them), `keywords`, `inventory`, `protocol`, `ident`. The results replace only the matching stored results of each tested target. |
| `-j N` | Tests N targets in parallel. Each target is a container; SQL Server needs about 2 GB. |
| validate fingerprint | `dist/.validated`. `test` does not repeat a `validate` of an unchanged tree. |

## Rules for sessions from other projects

- **One `test` per checkout at a time.** Do not start a second run while one is going (check
  `ps -eo args | grep "dbspecs test"`). Use `-j` instead.
- **Syntax results are keyed by example position.** If examples were added or removed, rerun that syntax spec
  on all targets.
- **A test that fails only under `-j`** (seen once with Manticore 29.9: Buddy was not ready for RENAME) should
  be rerun alone before you change a spec.

## Open

- `tooling/dbspecs/runner.py` still has an uncommitted change from the libdbspec session: the `ident` results
  record the texts the server answered (`texts`). It was left out of these commits on purpose. If it stays,
  its new `texts` field in `verification` needs an entry in `BUNDLE-FORMAT.md` (additive).
