# One place for what Renovate is told in a run (D3S-307)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-307](https://linear.app/d3space/issue/D3S-307). Requested by the owner in chat on
2026-12-23, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

All 8 commits to `scripts/renovate_run.py` are from 2026-12-17 to 2026-12-19, when the runner was
built and then allowed to open pull requests. The churn is a new feature settling. The next change is
most likely another Renovate setting, so that should be cheap and safe.

1. **The settings were put together in two places.** `run_lane` chose the forced settings and the rules,
   `execute` added the rest, and `execute` took nine parameters to do it.
2. **Safety rules without a test.** Weakening 3 of 4 refusals and 7 of 47 conditions made no test fail.
   Among them: a run without a token, and an error logged outside any repository. No test checked the
   container's `--rm`, capability and privilege flags, or its time limit.

## Design

The report, the container calls, the GitHub calls and the saved logs stay the same.

- `settings(config, repos, live, pull_requests)` returns all of Renovate's configuration for one run. It calls
  `forced`, which stays separate because it holds the rule about the dashboard approval.
- `execute(image, label, token, told, logs, run)` runs the container and saves its log; it no longer knows what
  the settings mean.
- The new tests are in `tests/test_renovate_run.py`. One compares the whole settings object of each kind
  of run, so a setting that is added, lost or moved to the wrong kind of run fails it.

## Rejected

- **An object for one run** (token, names, live, pull requests). It would shorten `run_lane`'s parameters
  too, but moves most of the file for a runner that is six days old.
- **Moving the settings to `config/renovate-runner.json`.** `dryRun` and the forced settings depend on the
  flags of the command, so the code would still have to choose.

## Not in this change

An unreadable answer to the token request stops every organization:
[D3S-308](https://linear.app/d3space/issue/D3S-308).
