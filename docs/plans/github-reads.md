# One module for GitHub reads (D3S-289)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-289](https://linear.app/d3space/issue/D3S-289). Design agreed with the owner in chat on
2026-12-21 (architecture review, candidate 1). The code is outside
`governance_review.allowed_paths`, so a person merges. Ships as two PRs.

## Why

1. **Three modules read GitHub**: `github.py`, `github_app.py` and `governance.GitHubReader`. Each
   caller decides what the JSON means: "merged or merged_at" is written five times, and the
   repository URL pattern three times.
2. **A missing field means different things.** If a reply has no head commit or target branch, the
   governance merge treats the PR as moved and drops a passing verification. The follow-up close
   refuses, and some task paths raise `KeyError`.
3. **Five paging loops.** Three have no page cap (reviews twice, PR comments), and commit statuses
   stop after the first 100.

## Design

- `github.RepoReads(repository_url, get)`: one read object per repository. `get(path)` is the
  adapter. `github.gh_get` uses the `gh` CLI, and in PR 2 the App's token is the second adapter.
  Each read keeps the credential it uses today. Merge steps use the App token, while the
  confirmation, check status, settlement and scans use `gh`.
- Callers receive `get` and build `RepoReads` themselves, because the scan covers many
  repositories. `github.GitHub` and `governance.GitHubReader` are removed.
- `Pull` is a fixed value (a named tuple). List replies produce the same value, and fields they
  leave out are `None`. `merged` is true when either `merged` or `merged_at` says so. If a reply
  has no number, state, head commit or target branch, the read raises `ProviderError`, so nothing
  is saved and the next turn retries. A scan turns that refusal into a `retry` row, and a merge
  turns it into a blocker.
- `Reviews` answers `approved_by(identity, commit)` and `veto`, and keeps the "latest review per
  reviewer" rule inside.
- One paging rule: every page is read until a short page, and the read refuses after
  `MAX_PAGES` (100) pages. Commit statuses are paged too.
- `github.confirm(reads, pr_url, commit, identity)` is the read-only merge confirmation.
  `RepoReads.pull_facts` keeps the settlement record's shape.
- Tests fake GitHub at `get`: an in-memory GitHub that answers request paths. `FakeApp.get`
  serves the state `FakeApp` writes, which replaces `FakeReader`.

## PR 1

`github.py` gets the new module. These callers move to it: governance (scan, gaps, merge
confirmation and recovery), the manager's merge confirmation and settlement, `merging`'s check
reads, and the CLI. `repo_name` moves to `github.py`.

## PR 2

`RepoApp` keeps only its writes and offers `app.reads`, backed by its token. `merging`, the merge
hooks, `open_pr` and the follow-up close read through it. The leftover review helpers become
private, and `FakeApp`'s read methods are removed.

## Rejected

- **Helper functions over raw JSON**: callers could still read the JSON, so "merged" would keep
  drifting.
- **A second, summary type for list replies**: more surface, and the existing count checks
  already refuse incomplete data.
- **Reading everything with one credential**: the confirmation would no longer be independent of
  the App that merged, and the App would need new permissions.

## Not in this change

GitHub writes, the merge sequence ([D3S-178](merge-routine.md)), the task and governance phase
rules, and the trusted-checkout proof.
