# Untangle `governance.py` (D3S-293)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-293](https://linear.app/d3space/issue/D3S-293). Requested by the owner in chat on
2026-12-22, from a static-analyzer report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

1. **One PR's facts travelled as loose arguments.** `intake`, `_eligibility` and `_new_record`
   passed the same 7 to 11 values along; the merge path did it with head, number, branch and base.
2. **Functions did several jobs.** `intake`, `policy`, `_eligibility`, `verify`, `merge` and
   `_gap_status` had 21 to 30 independent paths each.
3. **Refusal guards had no test.** 42 statements were uncovered, most of them refusals.

## Design

Behaviour does not change: same phases, refusal texts, order of gates and provider writes.
Public names and signatures stay.

- `_Reading` holds what one scan read about a PR and the policy it is judged by. `intake`
  builds it; `_closed_record` and `_open_record` return what to save, or the old one unchanged.
- `_eligibility` asks four questions in the old order: the PR (`_pull_refusal`), Renovate's
  commits (`_renovate_refusal`), the paths (`_path_refusal`), the registry (`_current_changes`).
- `policy` checks its four lists with `_listed`; the two provider lists share `_is_whole`.
- `verify` keeps the phase changes; `_check_evidence` and `_check_verdict` judge the result.
- `merge` stays one visible sequence of gates (D3S-291). Only the bodies of single gates moved
  out. `_GovernanceMergeHooks.authorize` owns the check before each provider write; it replaces
  `Governance._provider_write`, which had this one caller and took seven arguments.
- `_gap_status` splits into the first-parent walk, the outside merges and the registry answer.

## Rejected

- **Several files.** `policy` and `registry_changes` are used through `governance.`; moving them
  adds a re-export and no smaller interface.
- **Splitting `merge` further.** Its gate order is a security decision and must be read in one place.
- **A schema for the review block.** `readiness` shows each refusal text to the owner.
- **Fewer arguments for `intake`.** It is the public seam that tests and `scan` use.
- **Batching the reads and writes in loops.** `gaps` writes a failed row first so that a crash
  cannot leave a stale "current" row; the reads are one per repository, PR or commit.

## Not in this change

`refresh`, `confirm`, new gates, and `foreign_commit` accepting an empty commit SHA (Beads).
