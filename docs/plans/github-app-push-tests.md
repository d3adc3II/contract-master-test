# Test the push checks in github_app.py (D3S-310)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-310](https://linear.app/d3space/issue/D3S-310). Requested by the owner in chat on
2026-12-23. Found during [D3S-309](github-app-cut-off-answers.md). Tests only: nothing in
`contract_master/` changes.

## Why

`RepoApp.push` pushes a task's commit as the PR App. It refuses every branch outside `task/` and reports a
failed push. Both work, but no test failed when either check was removed: the old test for `main` accepted
any `ContractError`, and a failed push raises a `ProviderError`, which is one. Without the branch rule, that
test would have started a real `git push`, which fails because `/tmp` is no repository, and still passed.

## Design

The tests are in `tests/test_github_app.py`.

- **The branch rule:** eight other names are refused with the rule's own message, before Git starts and
  before a token is requested.
- **A failed push:** rejected, killed, timed out, or no Git at all. The error does not show the token.
- **Only forward:** real Git pushes to a local repository that stands in for GitHub. A new branch and a
  fast-forward arrive; another history and a step back are refused, and `main` never moves.

The real-Git test clears inherited `GIT_*` variables, so it cannot touch the repository it runs from, and
allows Git only the `file` protocol, so it cannot reach the network.

## Not in this change

Tests for a failed 1Password key read and for failed signing. Without a key or a signature, GitHub refuses
the request.
