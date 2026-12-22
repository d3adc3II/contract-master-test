# One helper to skip a command's options in the coordinator guard (D3S-305)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-305](https://linear.app/d3space/issue/D3S-305). Requested by the owner in chat on
2026-12-23, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

`contract_master/guard.py` mostly changes when a rule or a tool is added, so its churn follows the
coordinator's rules. The next rule should be cheap to add.

1. **Four helpers found the program or skipped its options**: `_program`, `_after`, `_git_subcommand`
   and `_skip_linear_options`. The first two searched for a program that `_unwrap` had already put
   first, and the last two were the same loop.
2. **44 of 132 weakened conditions made no test fail.** Among them: a runner without an agent or an
   environment counts as registered, a command inside `env -S`, and the default database path.

## Design

The guard gives the same answer as before for every command.

- `_check_words` splits the unwrapped command into `program` and `rest` once.
- `_skip_options(words, with_value, stop)` replaces the loops for git and for `orca linear`. A rule
  brings its options that take a value, and the options to stop at, if any.
- `_strip_wrapper` keeps its own loop: wrappers also take assignments, a duration or a whole command.
- The new tests are in `tests/test_guard.py`.

## Rejected

- **A table of rules.** The rules differ in what they look at (a subcommand, any argument, a flag's
  value), so a table would need a function per row and hide the order.
- **`argparse` for each program.** The guard would have to know every option of git, gh and Orca.

## Not in this change

Commands the guard should refuse but lets through: [D3S-306](https://linear.app/d3space/issue/D3S-306).
