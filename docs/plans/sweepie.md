# Sweepie: remove finished task checkouts on a schedule (D3S-295)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-295](https://linear.app/d3space/issue/D3S-295). Designed with the owner on 2026-12-22.
Decision record: [ADR 0002](../adr/0002-scripted-checkout-removal.md). Not implemented yet.

## Why

On 2026-12-22 `contract-master-tasks` held 133 checkouts (132 full clones, about 710 MB),
all clean by `git status`. The goal is less clutter; disk use is only reported. Ops watch
lists candidates and removes none, and the "Workspace cleanup" schedule is disabled.

## Design

### The script

One standard-library script, `scripts/sweep_checkouts.py`, with no LLM. It reports by
default and deletes only with `--delete`. It writes its result to
`~/.local/state/contract-master/`.

A systemd user timer on RH3 runs it on the 1st, 11th and 21st
(`OnCalendar=*-*-01,11,21`, `Persistent=true`). Linger is already on for `d3`. The first
two runs only report; the owner then adds `--delete`.

### What it may delete

A task checkout, and only when all of these hold. Anything that cannot be checked is kept.

1. **Finished**: the manager records its task as `done` or `superseded`, or its governance
   PR as merged or closed. A checkout is linked to a record by the recorded workspace
   path, or, for verification and merge clones, by its `HEAD` being a commit recorded on
   finished records only. Folder names and dates decide nothing.
2. **Nothing lost**: no uncommitted, untracked or stashed work, and every commit on every
   local branch is on a GitHub branch or pull request of the record's repository. A
   clone's `origin` is not proof: verification clones point at another local checkout.
3. **Not in use**: no live terminal or agent in it, and no other checkout borrows its
   objects (`.git/objects/info/alternates`).
4. **Left alone**: no file in it changed for 7 days.

It never touches a workspace, never passes `--force` to Orca, and keeps the manager's
ownership rows.

On 2026-12-22, by condition 1 alone: 91 checkouts were finished (46 by path, 45 by
`HEAD`), 7 belonged to escalated tasks and 35 matched no record. The 35 are kept and
listed. Conditions 2 to 4 were not measured.

### What it only lists

- Checkouts kept, each with the reason.
- Orca workspaces in every repository with no file change for 14 days.

### Sweepie

- Ops watch is renamed Sweepie: the bot, its automation and the current documents. The
  `ops` mode of `bot_precheck.py`, the folder `~/.orca/bots/ops-watch` and history
  entries stay.
- The `ops` precheck reads the script's last result and reports a failed run, a changed
  list, or no run for more than 12 days (the longest planned gap is 11). The script's list
  replaces Ops watch's own list of cleanup candidates.
- The "Workspace cleanup" bot is retired once the script has deleted successfully.

## To settle while implementing

- Whether any manager command reads the folder of a finished task again. If one does, keep
  that folder or change the command first.
- Ignored files are deleted with their checkout. Check what the current ones hold.
