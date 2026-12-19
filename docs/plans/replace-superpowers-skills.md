# Replace the superpowers skills

Manual manager change, approved by the owner in a chat session on 2026-12-19
(`docs/policies/skills.md`, "Manual manager changes"). It touches policies, skills and
`.claude/settings.json`, which are outside `governance_review.allowed_paths`, so a person
merges this PR. Linear: [D3S-265](https://linear.app/d3space/issue/D3S-265).

**Goal:** no phase depends on a skill whose process contradicts the workflow.

## Why

Superpowers assumes one Claude session that talks to a person and then implements.
`brainstorming` waits for an approval that a coordinator turn cannot get, `writing-plans`
ends in a handoff to a Claude implementer, and `verification-before-completion` demands a
fresh run where `cm-completion` allows reuse on equal trees. Its startup hook also tells
every session to use any skill that might apply.

## Decisions

| Was | Now |
|---|---|
| `brainstorming` | `cm-plan-contract` step 3, with `codebase-design` as a reference |
| `writing-plans` | `cm-plan-contract`, which takes over its "exactly one reasonable thing" rule and its acceptance coverage check |
| `systematic-debugging` | `diagnosing-bugs` phases 1-4; DeepSeek still writes the fix |
| `verification-before-completion` | `cm-completion` |
| Manual changes: the full superpowers flow | `grill-with-docs`, `tdd`, `code-review` |

- `docs/policies/superpowers.md` becomes `docs/policies/skills.md`. Links in older plans
  are repointed; their other text stays as history.
- Both superpowers installs are disabled for this repository only: `@synced` and
  `@anthropic-plugin-directory`, which another Orca profile enables.
- Rejected: the whole Matt Pocock flow. `implement` and `implement-spec` make Claude the
  implementer, `triage` bypasses the outbox, and `to-tickets` labels `ready-for-agent`.
- Every manual manager change gets one Linear issue labelled `manual` and
  `needs-approval`, so Linear shows every change to this repository. Before this, only
  some had one.
- Instructions and settings change in one PR, so no turn is told to use a disabled skill.

## Steps

1. Change the tests first; they fail.
2. Write the policy, skills, coordinator phases and settings.
3. Run `python3 -m unittest discover -s tests -v`.
4. Start a new session in the branch and confirm that superpowers is off and the
   `mattpocock-skills` are available.

## Rollback

Revert the PR. Nothing is stored in the manager database.
