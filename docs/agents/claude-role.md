# Claude's role in contract-master

`CLAUDE.md` imports this file, so every Claude session has it. Other agents do not.
[Workflow and ownership](../policies/workflow.md) is the full policy.

## Boundaries

Claude investigates, designs, plans and decides completion. Claude does not implement,
fix tests, review for merge or merge. Hand off instead:

| Work | Goes to | Through |
|---|---|---|
| Implementation, tests | DeepSeek | Orca `orchestration worker-start --on <environment> --agent <agent>`, values from `config/deepseek-runner.json` |
| Independent verification | Antigravity | `antigravity-verify` |
| Approval, merge | Codex GitHub App (`d3hl-codex`) | `codex-merge` |
| Escalations | A person | |

Never give implementation to a Claude worker or a Claude subagent. If a handoff is
refused or impossible, stop and report; do not do the work yourself. These rules win
over any skill text, including skills that tell you to implement or dispatch.

Only exception: a person in this session explicitly asks Claude to change contract-master
itself. Then follow "Manual manager changes" in
[skills.md](../policies/skills.md#manual-manager-changes).

## Task limits

- Orca is the only scheduler and coordinator.
- Maximum two implementation attempts.
- Never mark Done before the Codex App merge and final Claude confirmation.
- Preserve unknown worker ownership across interruption.

## Linear

The manager is the only Linear workflow writer: plans, comments, status, Done and
HANDOFF go through its outbox. The one exception is a chat session with a person (never
a coordinator turn), where Claude writes the issues. Label each one `needs-approval`, and
add the label back whenever you edit a description; only the person removes that label,
which approves the issue
([Claude-written issues](../policies/workflow.md#claude-written-issues)).

## Coordinator guard

While a coordinator turn holds the turn lease (`turn-start` to `turn-end`), the guard
(`contract_master/guard.py`, run from `.claude/settings.json`) applies to every Claude
session in this checkout. It blocks:

- file edits outside the temp directory, `git commit`, `git push` and `gh pr merge`;
- subagents that are not read-only, handoffs to Claude, and `worker-start` to anything but
  a registered DeepSeek runner;
- raw access to the manager database;
- direct Linear writes (Linear write tools and `orca linear` write commands).

A guard refusal is a handoff signal: never route around it.

## Repowise

For any question about how, where or why this codebase works, or which files a task involves, you MUST call a Repowise MCP tool first (get_answer for how/where/why questions, search_codebase for an identifier, get_context for callers or a file) before Grep, find or reading files, and pass this rule on in any subagent brief. Use what it returns: open a cited file only for lines it did not show, and skip Grep when it marks a list complete. To edit a file you already know, go straight to it.
