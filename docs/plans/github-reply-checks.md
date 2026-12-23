# Check GitHub replies field by field (D3S-318)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-318](https://linear.app/d3space/issue/D3S-318). Requested by the owner in chat on
2026-12-24, from a Repowise health report. The code is outside
`governance_review.allowed_paths`, so a person merges.
Follows [one module for GitHub reads](github-reads.md) (D3S-289) and
[the reply gaps](github-reply-gaps.md) (D3S-300).

## Why

`parse_pull` had 19 independent paths and `_run` had 12, because each tested a reply's shape in one
condition of nine terms. `required_checks` and `Reviews`, in the same file, already had a simpler
way: a small check raises `TypeError`, and one `except` turns it into `ProviderError`.

## Design

Every reply gives the same answer or the same refusal as before. Public names stay as they are.

- `_id`, `_text` and `_filled` return a field's value or raise `TypeError`, like `_list` and
  `_or_empty`. `parse_pull`, `_run` and `_status` read each field through one of them.
- `summarize_checks` holds the one `except` for check runs and commit statuses, as
  `required_checks` does for branch rules.
- `_latest(runs, key)` keeps the run with the highest ID per key. `summarize_checks` asks it once
  per name, and once per name and App.
- `failed_required` asks once whether a check is bound to an App.

## Rejected

- **Splitting `confirm`**, which the report also lists. It is a flat list of merge refusals, and
  their order decides which reads happen and which reason a person sees.
- **Building the `Pull` inside the `try`.** It would also turn a crash on a malformed optional
  field, such as a `head.repo` that is text, into a refusal. That changes behaviour.

## Tests

One new case: a commit status without a readable `state` is refused. The other refusals already had
tests. The old and the new code were also compared on generated replies.
