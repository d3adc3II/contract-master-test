# Consolidate project memory (D3S-177)

Manual manager change, I-3 Wave 1. Design agreed in a chat session on 2026-12-07.
Implemented by Claude in that session (`docs/policies/skills.md`, "Manual
manager changes"); merged by Antigravity review with the Codex App, or by a person.

**Goal:** each memory store has one job, and no project knowledge lives where the
policy says it must not.

| Store | Job |
|---|---|
| Manager database (SQLite) | Task state |
| Linear | Requirements and the per-task record, including HANDOFF |
| Beads issues | Bugs in contract-master itself |
| `bd remember` | Agent lessons |
| Mem0 | Personal preferences only; off in this repository |
| Claude auto memory (`MEMORY.md`) | Retired; off in this repository |

**Non-goals:** changing Beads or the manager database; changing Mem0 in other
repositories. **Anti-goal:** losing a lesson that only lives in Mem0 or Claude memory.

## State found (2026-12-07)

- Claude memory: `review-merge-blocked-hold.md` is already gone. Its rule ("check
  every check suite on the head before `review-merge --live`") exists only in the
  D3S-177 text; it is in neither `bd remember` nor a runbook. The folder holds one
  lesson written on 2026-12-07 (`verify-owner-actions-live`).
- Mem0 plugin 0.3.3: auto-capture is **on** for `d3hl/contract-master` (6021 events,
  337 flushes, last 2026-12-07). It holds project facts (worker terminal and repo
  IDs, workflow rules, stale "Codex verifies" text) and no personal preferences.
- The plugin's `pause` is plugin-wide (every repository); `forget` deletes the
  whole repository scope and cannot select single memories.

## Approaches

1. **Chosen: off in this repository only.** Commit `"mem0@mem0-plugins": false` and
   `"autoMemoryEnabled": false` in `.claude/settings.json`. Project settings outrank
   user settings for both keys (Claude Code settings reference, checked via Context7
   on 2026-12-07). Move useful lessons to `bd remember` first, then delete this
   repository's Mem0 memories. Other repositories keep Mem0; the switch is reviewed.
2. Rejected: `pause` Mem0. It stops Mem0 in every repository, wider than the issue.
3. Rejected: keep capture and purge from time to time. Project facts keep coming back.

## Decisions

- Harvest before delete (the person's condition): search Mem0 by category, keep only
  durable, non-secret lessons that are not already in docs or `bd remember`; drop
  snapshots (task, dispatch, terminal and repo IDs) and anything docs already say.
  The person sees the kept list in the chat before anything is deleted.
- Delete with the plugin's `forget --remote --yes --include-project-memory` (the
  person approved deleting the shared project memory too), after the harvest and
  before the settings switch stops the plugin loading here.
- The review-merge rule goes to `bd remember` and to `docs/operations/coordinator-prompt.md`
  next to `review-merge`, the runbook coordinators execute.
- `verify-owner-actions-live` moves to `bd remember`. Then the Claude memory files
  and `MEMORY.md` index are removed.
- `context-and-security.md` gets one short "Memory stores" section with the table
  above; its Mem0 paragraph says Mem0 is off in this repository.
- `tests/test_docs.py` pins the section, the runbook rule and both settings keys.

## Left to the builder

Exact wording of the doc section and runbook sentence; `bd remember` keys.

## Plan

Executed inline by Claude in the approving session. Global constraints: no secret
values in commands, docs or `bd remember`; no Mem0 deletion before the person has
seen the kept list; `python3 -m unittest discover -s tests -v` passes at the end.

Review focus (not covered by unit tests, checked by hand):
- Settings stay valid JSON and keep the guard hook (a broken file disables the guard).
- `.claude/settings.local.json` does not re-enable Mem0 (local outranks project).
- A harvested lesson carries no task, terminal, dispatch or repo ID snapshot.

### Task 1: Docs and settings, test first

**Files:** `tests/test_docs.py`, `.claude/settings.json`,
`docs/policies/context-and-security.md`, `docs/operations/coordinator-prompt.md`.

- [x] 1. Add `MemoryModelTests` to `tests/test_docs.py`:
  - `test_settings_turn_off_mem0_and_auto_memory`: `json.loads` of
    `.claude/settings.json` has `enabledPlugins["mem0@mem0-plugins"] is False`,
    `autoMemoryEnabled is False`, and still has `hooks.PreToolUse`.
  - `test_context_policy_names_a_store_for_each_kind`: `context-and-security.md`
    contains `## Memory stores` and each of `Manager database`, `Linear`,
    `Beads issues`, `bd remember`, `Mem0`, `MEMORY.md`.
  - `test_runbook_checks_every_check_suite_before_live_merge`:
    `coordinator-prompt.md` contains `every check suite` and `review-merge --live`.
- [x] 2. Run `python3 -m unittest tests.test_docs.MemoryModelTests -v`: 3 FAIL.
- [x] 3. Add both keys to `.claude/settings.json`; add the `## Memory stores` section
  (table from the design) before the Mem0 paragraph of `context-and-security.md`
  and say there that Mem0 is off in this repository; add the rule next to
  `review-merge --live` in `coordinator-prompt.md`.
- [x] 4. Rerun the three tests: PASS. Check `.claude/settings.local.json` has no
  Mem0 key.

### Task 2: Lessons to `bd remember` (outside the repository)

- [x] 5. `bd remember` the review-merge rule and `verify-owner-actions-live`.
- [x] 6. Search Mem0 per category (`project_knowledge`, `decisions_and_constraints`,
  `workflows`, `problems_and_fixes`, `results`); list candidates that are durable,
  non-secret and not already in docs or `bd memories`.
- [x] 7. Show the kept list to the person; on their word, `bd remember` each.

### Task 3: Delete and retire (outside the repository, after Task 2)

- [x] 8. `memory_cli.py forget --remote --yes --include-project-memory`; record its
  output. Then `search_memories` returns nothing for this repository.
- [x] 9. Remove the Claude memory files and `MEMORY.md` in
  `~/.claude/projects/-home-d3-orca-workspaces-Main-contract-master/memory/`.

### Task 4: Finish

- [x] 10. Full suite: `python3 -m unittest discover -s tests -v` OK.
- [ ] 11. Record the Mem0 state (capture was on; what moved; what was deleted) in
  the PR body; commit, push, open the PR linking D3S-177.
