# Close the ways past the coordinator guard (D3S-306)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-306](https://linear.app/d3space/issue/D3S-306). Requested by the owner in chat on
2026-12-23. The code is outside `governance_review.allowed_paths`, so a person merges.
Builds on [the option helper](guard-option-helper.md) (D3S-305).

## Why

During a turn the guard lets through ordinary ways to do what it refuses. Found while testing D3S-305:

1. The line after a trailing comment: `shlex` drops a comment together with its newline. It also starts
   a comment inside a word, as in `curl x/a#b && git push`.
2. `gh -R o/r pr merge` and `orca orchestration --json worker-start`: an option hides the subcommand.
3. `git push` in `if`, `for`, `{ }` or `bash -c`, or after `(cd x);`, which the lexer reads as one
   operator `);`.
4. GitHub MCP tools that merge or push, the Workflow tool (Beads `contract-master-9xh`), and commands
   run by the Monitor tool: the hook does not match them.
5. A raw `codex exec` or `agy`, or a handoff to Claude, in a command that cannot be parsed.
6. A call that the guard fails on. The hook then exits 1, and only exit 2 blocks.

## Design

- `segments` removes comments itself (from a `#` at the start of a word) and keeps the newline. After `)`
  a `#` may continue a word, so the text stays: too much is checked rather than too little. Any run of
  operator characters ends a command, except a redirection.
- Shell keywords count as wrappers, so the command after them is checked. The script of `bash -c` is
  checked like a command of its own; the other rules still see the whole line.
- The `gh` rule skips options before each subcommand. For Orca, `worker-start` anywhere after
  `orchestration` counts as a launch.
- GitHub MCP: only known reads pass, as for Linear. A new read tool with another name stays blocked until
  it is added. A pattern such as `*_read` is not enough: `mark_all_notifications_read` is a write.
- Workflow is always refused, because its script chooses its subagents in code. A Monitor command is
  checked like a Bash command.
- `main` turns an exception from `check` into a refusal, during a turn only.
- `timeout -- 5 <command>` was read wrongly too, and is fixed.

## Rejected

- **Blocking only `merge_pull_request` and `push_files`.** A renamed or new write tool would pass.
- **A real shell parser.** It needs a dependency; the manager uses only the standard library.
- **Looking into `eval`, backticks, a `$( )` inside double quotes, shell functions, `sudo`, `xargs`,
  script files and `gh api`.** No list would be complete. The guard is a guard rail for an honest
  agent, not a sandbox.

## Tests

`tests/test_guard.py`: each form above is refused, and reads in the same forms pass. The guard acts
only during a turn, which one gate decides for every rule; its tests also cover a call that fails.
