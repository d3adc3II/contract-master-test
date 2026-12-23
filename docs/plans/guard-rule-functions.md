# One function per rule in the coordinator guard (D3S-315)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-315](https://linear.app/d3space/issue/D3S-315). Requested by the owner in chat on
2026-12-24, from a Repowise health report. The code is outside
`governance_review.allowed_paths`, so a person merges.
Follows [the option helper](guard-option-helper.md) (D3S-305) and [the closed gaps](guard-gaps.md)
(D3S-306).

## Why

`contract_master/guard.py` changes when a rule or a tool is added, and each new rule made one of two
functions longer: `check` had 20 independent paths and `_check_words` had 22. The Linear and GitHub
branches of `check` also repeated the same steps.

## Design

The guard gives the same answer as before, reason included.

- `_check_words` unwraps the command, refuses the manager database, then asks one function per rule:
  a raw verifier run, git, `bash -c`, gh, Orca Linear writes, a handoff to Claude, `worker-start`.
  The first reason wins, so the order stays visible in one place.
- `check` passes subagents to `_check_agent` and every MCP tool to `_check_mcp`, which holds the
  Linear and GitHub read lists.
- A new rule on a command is one function and one line.

## Rejected

- **A table of rules.** Rejected in D3S-305 for the same reason: the rules look at different things.
- **Splitting `_strip_wrapper`.** D3S-305 keeps its loop: wrappers also take assignments, a duration
  or a whole command.
- **Changing `governance.py` and `adapters.py`**, which the report also lists. What is left of their
  score is commit history and flat lists of refusals. D3S-293 keeps the gate order of `merge` in one
  place, and D3S-302 rejected a split of `adapters.py` by job.

## Tests

No new tests: `tests/test_guard.py` already fails when any one of these rules is removed. The old and
the new guard were also compared on generated tool calls.
