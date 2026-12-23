# A scheduled script may also delete clean finished or stale workspaces

Extends [ADR 0002](0002-scripted-checkout-removal.md). Orca's native `orca workspace cleanup`
keeps clean finished workspaces whenever ignored local files (such as `__pycache__` or
`node_modules`) are present, and the separate `workspace-cleanup` bot was manual-only, so
old non-root branch workspaces still accumulated. `scripts/sweep_checkouts.py` now handles
non-root branch **Workspaces** alongside **Task checkouts** on the same 1st/11th/21st timer,
behind its own `--delete-workspaces` flag (report-only for two runs first) while **Sweepie**
remains strictly read-only.

A non-root branch **Workspace** is removed only when it has no uncommitted, untracked,
stashed, or unpushed work, no live terminal, agent, or process, only allowlisted regenerable
ignored files, and either (a) a merged or closed PR with matching `HEAD` untouched for at
least 1 day (removed with `orca worktree rm --delete-branch`) or (b) no open PR and untouched
for at least 14 days (removed with `orca worktree rm`). Root checkouts, folder workspaces,
and dirty or non-regenerable workspaces are never deleted; they are reported in
`sweep-result.json` for Sweepie to surface in `#bot-ops`.

## Considered options

- **Let the Sweepie LLM bot run `orca worktree rm`**: rejected for the same reason as ADR
  0002—deletion is irreversible and LLM decisions cannot be deterministically tested.
- **Disable Orca's native `orca workspace cleanup`**: rejected; Orca's host-wide rules
  remain active for standard clean worktrees while `sweep_checkouts.py` covers task
  checkouts, regenerable-ignored-file workspaces, and `#bot-ops` audit reporting.
