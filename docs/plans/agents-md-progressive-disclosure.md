# AGENTS.md by progressive disclosure

Manual manager change, asked for by the owner in a chat session on 2026-12-19
(`docs/policies/superpowers.md`, "Manual manager changes"). `AGENTS.md`, the policies
and the coordinator prompt are outside `governance_review.allowed_paths`, so a person
merges this PR. Linear: [D3S-264](https://linear.app/d3space/issue/D3S-264),
created after the merge.

**Goal:** the root file holds only what every task needs, and each other rule has one
home that is read when its work starts.

## Decisions (owner, 2026-12-19)

- `workflow.md` and `superpowers.md` are no longer imported into every Claude session.
  `AGENTS.md` says when to read them. A coordinator turn reads `workflow.md` at the start
  and `superpowers.md` in Planning, because the prompt relied on the imports.
- Claude-only rules live in `docs/agents/claude-role.md`, imported by `CLAUDE.md`.
  `AGENTS.md` is pinned context for workers, so it holds only shared rules.
- In a chat session, `context-and-security.md` and `HANDOFF.md` are read when relevant.
  A coordinator turn still always reads both.

## Layout

```
AGENTS.md                  every agent: purpose, every-task rules, reading index
CLAUDE.md                  imports AGENTS.md and the Claude role
docs/agents/               how agents work here: claude-role, beads, issue-tracker,
                           triage-labels, domain
docs/policies/             workflow, superpowers, context-and-security
docs/contracts/ onboarding/ operations/ knowledge/ adr/ plans/   unchanged
```

## Steps

1. Change `tests/test_docs.py` first; it fails.
2. Write the files above; repoint the references to the old locations.
3. Run `python3 -m unittest discover -s tests -v`.
