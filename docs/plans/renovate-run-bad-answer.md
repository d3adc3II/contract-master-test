# An unreadable GitHub answer fails one organization, not the whole run (D3S-308)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-308](https://linear.app/d3space/issue/D3S-308). Requested by the owner in chat on
2026-12-23. The code is outside `governance_review.allowed_paths`, so a person merges.

## Why

The [runner's design](renovate-runner.md) says that one organization failing does not stop the other.
Three kinds of answer from GitHub broke that: the script stopped with an error, printed no report and ran
no further organization.

1. **The answer to the token request** is not JSON, is not a JSON object, or is cut off.
2. **The answer about one repository's issues or pull requests** is cut off. `http.client` raises an
   `HTTPException` for that, which is neither an `OSError` nor a `ValueError`.
3. **A refusal about one repository** whose connection drops while GitHub's reason is read. That raises
   an `OSError`.

## Design

- `UNREADABLE`, the errors that mean "GitHub's answer cannot be used", now includes `HTTPException` and
  `OSError`. A cut-off answer about a repository then fails that repository, like other unreadable answers.
- `mint` turns an unreadable token answer into a `ProviderError`, which `run_lane` already reports for
  that run. The message names only the type of the error, because the answer may hold the token.
- A refused token keeps GitHub's own reason in the report.
- The tests send each kind of answer through the real `github_app.http`.

## Rejected

- **Catching more in `run_lane`.** It would also catch a mistake in the script or in the configuration,
  such as a missing key, and report it as GitHub's fault.
- **Changing `github_app.http`.** The manager uses it to push, approve and merge, so that needs its own
  look at what each caller does with an answer it cannot read.
