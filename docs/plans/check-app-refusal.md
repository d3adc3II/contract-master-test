# Refuse a check run whose app is not an object (D3S-328)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-328](https://linear.app/d3space/issue/D3S-328). Requested by the owner in chat on
2026-12-24. The code is outside `governance_review.allowed_paths`, so a person merges.
Same fault as [D3S-327](https://linear.app/d3space/issue/D3S-327), in another read.

## Why

`RepoReads.check_passed` tells the merge routine whether `codex-verification` already passed on the
head. It read a run's `app` without checking it. Text, a number or a filled list raised
`AttributeError`, so a merge command ended in a traceback instead of its JSON error. An empty value
of the wrong type, such as `""`, counted as no App. None of this has been seen in a real reply.

## Design

`check_passed` reads `app` through `_or_empty` and refuses with the message `checks` uses. The merge
routine asks before its first write, so a refusal there writes nothing to GitHub. A missing or null
`app` still means the check did not pass.

Only runs of the asked name are checked, and the read stops at the first run that passed: a bad run
after it does not change the answer. An `app` object without a usable `id` still counts as not
passed, as before.

## Rejected

- **Reading each run through `_run`**, as `checks` does. It would also refuse an entry that is not an
  object, which `check_passed` counts as not passed.

## Tests

`tests/test_github_reads.py`: eight values of other types are refused, and a run without an `app`
did not pass.
