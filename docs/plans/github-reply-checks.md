# Check GitHub replies field by field (D3S-318)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-318](https://linear.app/d3space/issue/D3S-318). Requested by the owner in chat on
2026-12-24, from a Repowise health report. The code is outside
`governance_review.allowed_paths`, so a person merges.
Follows [one module for GitHub reads](github-reads.md) (D3S-289) and
[the reply gaps](github-reply-gaps.md) (D3S-300).

## Why

`parse_pull` had 19 independent paths and `_run` had 12, because each tested a reply's shape in one
condition of nine terms. `required_checks`, in the same file, already had a simpler way: a small
check raises `TypeError`, and one `except` turns it into `ProviderError`.

## Design

Every reply gives the same answer or the same refusal as before. Public names stay as they are.

- `_id`, `_text` and `_filled` return a field's value or raise `TypeError`, like `_list` and
  `_or_empty`. `parse_pull`, `_run` and `_status` read each required ID and string through one of
  them. Optional PR fields are read as before.
- `summarize_checks` holds the one `except` for check runs and commit statuses, as
  `required_checks` does for branch rules.
- `_latest_runs(runs, key)` keeps the run with the highest ID per key. `summarize_checks` groups
  the runs with it twice: by name, and by name and App.
- `failed_required` asks once whether a check is bound to an App.

## Rejected

- **Splitting `confirm`**, which the report also lists. It is a flat list of merge refusals, and
  their order decides which reads happen and which reason a person sees.
- **Refusing a malformed optional field too.** A `head.repo` that is text still raises
  `AttributeError`, as before. Turning that into a refusal changes behaviour.

## Tests

New cases: a commit status without a readable `state`, and a PR whose head commit or target branch
is not a string, are refused. With any one field check removed, `tests/test_github_reads.py` fails.
The old and the new code were also compared on generated replies.
