# Linear issue templates in the workflow

Manual manager change (see [skills policy](../policies/skills.md#manual-manager-changes)).

## Design

The Linear workspace has three templates that match the workflow (Executable Task,
Feature Parent, Bug Report) and three older ones (Work Task, Agent Task, Issue Work).
The older ones are not part of the workflow and get archived by hand in Linear.

- `docs/templates/issue.md` stays the specification of the machine block and names
  the three Linear templates with their use. If the two disagree, the repository
  file wins.
- `docs/policies/workflow.md` tells Claude to write issues in the layout of those
  templates and links the template file from Intake.
- The illustrative block used an all-zero SHA, which passes the `base_commit`
  pattern. It now uses a placeholder that fails validation if copied unchanged.
- The template file names the `repo:<name>` label rule and links the onboarding
  section that defines it.
- Tracking parents are recognised only once they have children
  (`contract_master/adapters.py`, `normalize`). Rule chosen over a code change:
  create child issues before removing `needs-approval` from a Claude-written parent.

Rejected: a `tracking` label in intake (a code change for a gap the rule closes).

## Steps

1. Edit `docs/templates/issue.md` and `docs/policies/workflow.md` as above.
2. Run `python3 -m unittest discover -s tests -v` (documentation only; no new test).
3. Open a PR; merge by Codex review or a person.
