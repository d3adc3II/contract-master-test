# Plan: record the advisory Orca bots

Status: done (2026-12-03). Manual manager change requested by the owner in a chat
with Claude ([Manual manager changes](../policies/skills.md#manual-manager-changes)).

**Goal:** The repository says which Orca bots watch the Contract Master workflow,
what wakes them, and that they hold no workflow authority.

**Context:** On 2026-12-03 the owner replaced single-purpose bots with four combined
bots (Intake desk, PR desk, Ops watch, Owner briefing), created from proposal cards
they accepted, and gave each Orca automations. The old bots' schedules were
disabled. Nothing in the repository recorded this, so a coordinator or reviewer could
mistake a bot for a second scheduler or workflow writer.

## Design

- Record the bots in [Orca coordination and recovery](../operations/orca.md),
  section "Advisory bots", next to the coordinator automation. Rejected: a new
  `config/orca-bots.json`, because nothing reads it and an untested record drifts.
- State the boundary: bots read and report to their owner's chat only. They never
  write Linear, comment on or review pull requests, merge, release workers or delete
  workspaces. They are not part of the workflow ownership table, and their findings
  are hints, as a notification is (the coordinator re-reads current state).
- Event automations deliver to the bot's chat (`--results-to chat`), because the
  default for event-only automations answers in the issue or pull request thread,
  which would be a write.

## Steps

- [x] Add "Advisory bots" to `docs/operations/orca.md` with each bot, its
      automations, triggers and the read-only boundary.
- [x] Run `python3 -m unittest discover -s tests -v` (docs only; no new test, since
      no behavior changes).
- [x] Open a governance PR. Codex review or a human merge.
