# Refuse a PR whose head.repo is not an object (D3S-327)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-327](https://linear.app/d3space/issue/D3S-327). Requested by the owner in chat on
2026-12-24. The code is outside `governance_review.allowed_paths`, so a person merges.
Follows [the field checks](github-reply-checks.md) (D3S-318), which left this crash as it was.

## Why

`parse_pull` read `head.repo` without checking it. Text, a number or a filled list raised
`AttributeError`:

- a command such as `codex-merge` ends in a traceback instead of its JSON error;
- a scan already keeps going, but its `retry` row says "'str' object has no attribute 'get'".

An empty value of the wrong type, such as `""`, counted as no head repository. A governance scan
could then refuse the PR as a fork, and other commands went on. None of this has been seen in a real
reply.

## Design

`parse_pull` reads `head.repo` through `_or_empty`, inside the `try` that refuses the reply. Missing
and null still mean no head repository: GitHub sends null when the fork was deleted. Every command
that reads the PR now refuses the other values, including the ones that never use `head.repo`.

## Not in this change

- `RepoReads.check_passed` reads a check run's `app` in the same unchecked way.
- An object without a `full_name` still means no head repository.

## Tests

`tests/test_github_reads.py`: an object and null are read, and eight values of other types are
refused.
