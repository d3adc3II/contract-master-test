# Refuse malformed GitHub replies, and match required checks by their App

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-300](https://linear.app/d3space/issue/D3S-300). Follows
[D3S-299](github-read-tests.md). Closes Beads `contract-master-ecy`. The code is outside
`governance_review.allowed_paths`, so a person merges.

**Goal:** every GitHub read in `contract_master/github.py` refuses a reply it cannot read
with `ProviderError`. The merge routine stops on a failed required check only when the check
comes from the source the branch rules require.

**Non-goals:** the 60-second wait, the merge steps, and any other read.

## Design

1. **Malformed replies.** `base_tip`, `required_checks`, `checks` (through
   `summarize_checks`) and `pull_facts` check the shape they read and raise `ProviderError`
   (`… is unreadable; preserve review state`), like `parse_pull` and `Reviews`. A check run
   must have an integer `id`, a string `name` and `status`, and a string or null
   `conclusion`. Its `app` may be missing (no App then), but an `app` must have an integer
   `id`. A commit status must have a string `context` and `state`. Every list in the branch
   rules must be a list or absent.
2. **Required checks carry their App.** `required_checks` returns sorted
   `RequiredCheck(context, app_id)` values, with `app_id` None when any source may post the
   check:
   - rulesets: `integration_id`, when present;
   - classic protection: `checks[].app_id`, with null or `-1` meaning any source. GitHub
     also lists the same names in `contexts`, so a name from `contexts` counts as unbound
     only when `checks` does not list it. Seen on contract-master `main`, 2026-12-23: both
     lists hold `unit (3.9)` and `unit (3.13)`, and `checks` binds them to App 15368.
3. **Failed checks carry their source.** `summarize_checks` keeps the latest check run per
   name *and App*, so another App's newer run cannot hide the bound one, and adds those that
   failed as `failed_sources`: sorted `[name, app_id]` pairs, check runs with an App only.
   `pending` and `failed` stay as before (latest run per name, every commit status), now
   without repeats. `failed_required(checks, required)` returns the required names that
   failed: a bound check only by that App's latest run, an unbound one by name in `failed`.
   `merging._merge` uses it at the deadline.
4. **`stale` fails.** It joins `FAILED_CONCLUSIONS`. A required check passes only as
   `success`, `skipped` or `neutral`
   ([GitHub docs](https://docs.github.com/en/pull-requests/reference/status-checks)).
5. **A pending review replaces nothing.** `Reviews` skips `PENDING` as it skips `COMMENTED`.

## Rejected

- **Match a bound check against commit statuses too.** The issue settles that a status
  waits. Waiting is safe: the next turn reads again, while an escalation is final.
- **Treat a run without an `app` as malformed.** GitHub always sends one, and without it the
  run can only match an unbound check, which is the safe direction.
- **Return an object from `checks`.** A dict with one more key keeps the callers and the
  `cm-completion` skill's reference to `summarize_checks` as they are.

## Steps (test first)

1. `tests/test_github_reads.py`: one test per row of the issue's table, plus a malformed
   commit status, rule entry and branch reply. Red, then the checks in `github.py`.
2. `tests/test_github_reads.py`: `required_checks` with ruleset `integration_id`, classic
   `checks` (null and `-1` unbound), and `contexts` that `checks` already lists. Then
   `summarize_checks` per App, `failed_sources`, `failed_required` and `stale`.
3. `tests/test_merging.py`: a bound required check that fails from its App stops; the same
   name failed by another App or by a commit status waits; an unbound one still stops by
   name; a `stale` required check stops. `tests/support.py`'s `FakeApp` gets App IDs on its
   required checks. Then `merging.py`.
4. `tests/test_github_reads.py`: a `PENDING` review after a change request keeps the veto,
   and after an approval keeps the approval. Then `Reviews`.
5. Full suite, `cm-trust-review`, then a review of the branch and the PR.

## Done when

The issue's acceptance criteria pass and a person merges the PR.

**Undo:** revert the PR.
