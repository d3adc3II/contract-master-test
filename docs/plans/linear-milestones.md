# Plan: Linear milestones without a new writer

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"),
agreed with the owner in a chat on 2026-12-09.

## Goal

Keep project milestones current without adding an automated Linear writer. Linear
already computes milestone progress from issue status and shows it on initiative
timelines; what is left is putting issues in the right milestone and noticing drift.

## Design

1. **Claude-written issues** (`docs/policies/workflow.md`): when the issue's project
   has an open milestone that fits the work, Claude sets it. A milestone is planning
   metadata: the manager does not read it (no code in `contract_master/` refers to
   it), it is not part of the task revision, and setting it alone needs no
   `needs-approval`. Claude never creates a milestone or sets a target date unasked.
2. **Intake desk** (advisory bot, read-only): its weekday summary also reports
   milestone drift: open project issues with no milestone while the project has an
   open one, a milestone past its target date, and a milestone with no open issues.
   The owner sets dates and closes milestones. The bot prompt and `SOUL.md` live in
   `~/.orca/bots/intake-desk` on ntnsg-rh3, outside this repository;
   `docs/operations/orca.md` records the change.

## Rejected options

| Option | Why rejected |
|---|---|
| Coordinator milestone writes through the outbox | A new outbox kind and a governance change; more requests per daily turn (against initiative I-4); contract-master's own work is mostly manual changes the coordinator never sees. |
| A bot or Linear Agent automation that writes milestones | A second automated Linear writer outside the outbox; bots are read-only ("Advisory bots" in `orca.md`). |

## Tests

`tests/test_docs.py` `MilestoneDocsTests`: the workflow rule and the Intake desk row.
