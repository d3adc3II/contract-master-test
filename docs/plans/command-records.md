# Make each manager command one record (D3S-288)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-288](https://linear.app/d3space/issue/D3S-288). Design agreed with the owner in chat on
2026-12-21. The code is outside `governance_review.allowed_paths`, so a person merges.

## Why

1. One command's facts were spread over three tables (`COMMANDS`, `LEASE_COMMANDS`,
   `REPORT_METHODS`) and four functions in `__main__.py`. The list of `--live` commands was
   written out twice.
2. The parser and the command sheet could disagree, and did: `verify` refuses to run without
   `--verifier-output`, but the sheet left it out, because the coordinator prompt was 8
   characters under its 7,500 cap.
3. A command left out of `LEASE_COMMANDS` asked for no lease, and nothing pointed that out.

## Design

- `COMMAND_RECORDS` in `__main__.py` holds one `Command` per command: name, positionals, lease
  need, handler, whether it can go live, options. The parser, the dispatch in `run` and
  `syntax_sheet` read only these records.
- The lease need has no default, so a record that does not state it fails on import.
- The sheet has two lists, with and without `--lease LEASE`. Not repeating the flag makes room
  for `--verifier-output`.
- The parser requires `verify --verifier-output`, as it already does `--lease`. Leaving it out is
  now a usage error (exit 2), not a JSON error (exit 1).
- `open-pr`, `codex-merge` and `close-escalated-pr` have one handler each. `live_github_write`
  holds the dry run and the live gate they share; the gate's logic is unchanged.
- Handlers look names up when called, so tests can still patch them in `__main__`.
- A handler receives a `Call`: the arguments, the registry, and the manager, store or governance
  engine, opened only when asked for. So `bundle`, `latest-handoff` and `validate-issue`, which never
  used the database, no longer open it. `doctor` still does: an unreadable database is a blocker.

## Tests

Tests check the parser and the sheet, not the records. A test reads every option from the parser
and expects it on the sheet.

## Rejected

- **A new `commands.py`:** one user, and the tests patch names in `__main__`.
- **Raising the prompt's size cap**, or leaving `--verifier-output` off the sheet with a note.
- **Keeping the old tables as derived views:** only tests read them.
- **A glossary entry:** "command record" is an implementation detail.

## Not in this change

The arguments preflight builds for the review steps, the repeated checkout check in `review-gap`,
the live gate of `review-merge`, and oddities such as `draft-followup --file`.
