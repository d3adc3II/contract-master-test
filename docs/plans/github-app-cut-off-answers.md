# A cut-off or unreadable GitHub answer is a provider error (D3S-309)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-309](https://linear.app/d3space/issue/D3S-309). Requested by the owner in chat on
2026-12-23. Follows [D3S-300](github-reply-gaps.md) and
[D3S-308](renovate-run-bad-answer.md). The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

The manager opens, approves and merges PRs through `github_app.http`. After a `ProviderError` it keeps
its state and the next turn retries. Some answers raised another error instead:

1. **An answer that is cut off, is not JSON or is not valid HTTP** (`IncompleteRead`, `JSONDecodeError`,
   `BadStatusLine`). The CLI already reported the JSON error, as a `ValueError`. The other two are an
   `HTTPException`, which it does not catch, so it ended in a traceback.
2. **A refusal whose reason cannot be read.** Its status was lost too, and the merge routine decides by the
   status: after 405, 409 or 422 it reads the PR again.
3. **A token answer that is not an object** (`AttributeError`).

## Design

- `http` raises `ProviderError` when no whole answer arrived. The message names the type of the error or
  says that the JSON is unreadable; it never quotes the answer, which may hold a token.
- `_refusal_reason` reads GitHub's reason for a refusal and falls back to the HTTP one, so the status is
  always kept.
- `RepoApp.token` refuses an answer without a token in any shape.
- **A write whose answer is cut off may have happened.** `http` cannot tell. The callers already read the
  state again before they repeat a write: the merge routine reads the PR, its reviews and the check, `open_pr`
  looks for the branch's PR, and the follow-up close looks for its comment and the PR's state. A new test in
  `tests/test_merging.py` shows it for the check, the approval and the merge.

## Rejected

- **Retry inside `http`.** It would repeat a write that may have happened.
- **Catch the errors in each caller.** Every new caller would have to remember it.

## Not in this change

A successful JSON answer to `open_pull` that is not a PR still raises `KeyError` or `TypeError`. The next run
finds the PR by its branch.
