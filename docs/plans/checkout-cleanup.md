# Remove verification checkouts without a permission prompt (D3S-286)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-286](https://linear.app/d3space/issue/D3S-286). Requested by the owner on 2026-12-20.

## Why

Coordinator run 920 (2026-12-20) ended `dispatch_failed`. Its turn removed two verification
checkouts with `rm -rf "$D/$x"`, and Claude Code asked for permission because the variables
could be empty. No document gave a cleanup command, so the turn wrote its own.

## Design

Step 7 of "Independent verification" in `docs/operations/orca.md` gives the command: one
`rm -rf` for each checkout, with or without a verdict, the path written in full. `tests/test_docs.py` holds the text.

Rejected: `"${D:?}/${x:?}"`, which still depends on the turn writing the expansion
correctly; a manager command that removes checkouts, which is more code than this needs.

## Checked

A headless `claude -p --permission-mode auto` ran a literal `rm -rf` on an empty probe
directory under `/home/d3/orca/workspaces/contract-master` with no permission denial. It has
not yet been seen in a scheduled coordinator turn.
