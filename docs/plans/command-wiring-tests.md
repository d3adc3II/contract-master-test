# Test that every command reaches its module (D3S-298)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-298](https://linear.app/d3space/issue/D3S-298). Requested by the owner in chat on
2026-12-22, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

1. **Most commands were never run by a test.** A log of every dispatch during the full suite,
   subprocesses included, showed 30 of 51 commands missing and 3 that ran only in a failing case.
   Line coverage hides this: a one-line handler counts as covered when the module is imported.
2. **Nothing asked for a test when a command was added.** [D3S-288](command-records.md) put each
   command in one record, but its tests check the parser and the sheet, not the handlers.
3. **Two small copies.** The refusal of an unknown governance record was written four times in
   `__main__.py`, and preflight had its own copy of `list_outbox`.

## Design

Behaviour does not change: same commands, arguments, lease needs, results and refusal texts.

- `tests/test_commands.py` runs each command through the parser and `run`. The table `CALLS` holds
  the words, the call they must make and its arguments. The modules are replaced by fakes with the
  real names and signatures, so a wrong method name or argument count fails too.
- `OWN_TEST` names the commands that one row cannot show. Both together must equal
  `COMMAND_RECORDS`, so a new command without an entry fails the suite.
- Other tests check how `Call` opens each module: the database, registry, lease and Linear workspace.
- `known_record` holds the refusal. `review-show` uses it directly, so `review_show` is gone.

## Rejected

- **A whole task through the CLI.** The modules' tests already cover the lifecycle; only the
  connection was missing.
- **A test that reads the handlers' source.** It would repeat the records instead of running them.
- **`known_record` in `governance.py`.** `verify`, `merge` and `confirm` make the same refusal, but
  load the record in a transaction of their own.

## Not in this change

The command records' design, `reconcile` in `preflight_steps` (it runs with the lease preflight
holds) and the live gate of `review-merge`.
