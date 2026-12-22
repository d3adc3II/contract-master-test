# Sweepie: remove finished task checkouts on a schedule (D3S-295)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-295](https://linear.app/d3space/issue/D3S-295). Designed with the owner on 2026-12-22.
Decision record: [ADR 0002](../adr/0002-scripted-checkout-removal.md). Implemented; the live
steps at the end are the owner's.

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
   PR as `done` or `closed`. A checkout is linked to a record by the task's `workspace`
   field, or, for verification and merge clones, by its `HEAD` being a commit recorded on
   finished records and on no unfinished one. Folder names and dates decide nothing.
2. **Nothing lost**: no uncommitted, untracked or stashed work, and every commit stored in
   it is on a GitHub branch or pull request of the record's repository, including one that
   only the reflog or a fetch by commit id left behind. A clone's `origin` is not proof:
   verification clones point at another local checkout. Ignored files must be regenerable
   (`__pycache__`, `node_modules`, `dist`, `*.egg-info`, `*.tsbuildinfo`): some checkouts
   hold an ignored Beads or manager database. A checkout is also kept when its index flags
   can hide edits, or its own Git config defines a filter, which `git status` would run.
3. **Not in use**: no process, live terminal or agent in it, no linked worktree elsewhere,
   and no known checkout borrows its objects (`.git/objects/info/alternates`).
4. **Left alone**: no working file or local Git log changed for 7 days. The rest of `.git`
   does not count, because `git status` and `git fetch` rewrite it.

Use, age and cleanliness are checked again right before the removal, because the GitHub
fetch in between can take minutes. Only full clones directly inside `contract-master-tasks`
are considered. The script never touches a workspace and keeps the manager's ownership rows.

A report-only run against the manager's records on 2026-12-22, with every condition: 88
removable, 45 kept.

Known limits: a process of another user is not visible, and a borrower that Orca does not
know is not found. A governance record that stays `ineligible` or `escalated` after its PR
closed keeps its checkout.

### What it only lists

- Checkouts kept, each with the reason.
- Orca workspaces in every repository with no file change for 14 days.
- Free disk space on RH3.

### Sweepie

- Ops watch is renamed Sweepie: the bot, its automation and the current documents. The
  `ops` mode of `bot_precheck.py`, the folder `~/.orca/bots/ops-watch` and history
  entries stay.
- The `ops` precheck reads the script's last result and reports a failed run, a changed
  list, or no run for more than 12 days (the longest planned gap is 11). The script's list
  replaces Ops watch's own list of cleanup candidates.
- The "Workspace cleanup" bot is retired once the script has deleted successfully.

## Settled while implementing

- No manager command reads the folder of a finished task: `claim`, `handoff` and `open-pr`
  use the recorded path only in unfinished phases or as text.
- 84 checkouts are registered in Orca as projects of their own. Orca has no command that
  forgets a project, so the script hides each one it removed.
- The GitHub login is in a keyring on Orca's own D-Bus, which a timer does not inherit. The
  script looks for the bus that has it, as `antigravity-verify` does.

## Live steps, after the merge

1. Update the trusted checkout, then install the timer ([Checkout sweep](../operations/orca.md#checkout-sweep)).
2. Rename the bot to Sweepie in Orca, and its automation `b70ed51c…`.
3. In `~/.orca/bots`, change the name in Ops watch's `SOUL.md` and `AGENTS.md` and in Owner
   briefing's `SOUL.md`, and replace Ops watch's own cleanup list with `sweep-result.json`.
4. After two reports, add `--delete`. After the first removal, retire the Workspace cleanup bot.
