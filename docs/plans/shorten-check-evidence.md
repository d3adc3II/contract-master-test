# Leave passing-test lines out of check evidence (D3S-319)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-319](https://linear.app/d3space/issue/D3S-319). Requested by the owner in chat on
2026-12-24. Beads bug: `contract-master-ag5`. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

`antigravity-verify` and `codex-verify` pass the whole prompt as one command-line argument, and
Linux limits one argument to 128 KB. The prompt contains the check evidence. contract-master's
`unit` check prints about 127 KB, nearly all of it one line per passing test, so the verifier failed
to start with `Argument list too long` (governance PR #196, 2026-12-20). The coordinator then trimmed
the evidence by hand.

## Design

`evidence.run_checks` removes passing `unittest -v` results from each check's output and adds one
line after the sandbox line: `omitted: N passing unittest results; all other output is as printed`.

- Only a complete passing result goes: a test name, its dotted path in brackets, and `... ok`. A test
  with a docstring prints its name and its result on two lines, and both go.
- The next test or the summary must follow directly. A test can print `ok` itself and then fail; its
  lines stay.
- Failures, errors, skips, warnings and the summary stay, and so does everything a test printed. A
  passing test that printed to stderr also keeps its name; one that printed to stdout does not.
- Output without such lines, like that of the npm and pytest checks, does not change.
- `passed` still comes from the exit code, never from the text.

It applies to every caller of `run_checks`: `inspect-checkout`, `review-inspect` and `run-checks`.
Stored evidence of earlier verifications is not rewritten.

## Rejected

- **Trimming in the wrappers.** The verdict must repeat the check results it was given, and the
  coordinator pastes them, so they must be short before the prompt is written.
- **Dropping `-v` from the registered check.** It would fix one repository's log only.
- **A size limit that cuts any output.** It could cut a failure. A check that prints more than 128 KB
  of other output still fails to start the verifier, and the coordinator escalates.
- **Sending the prompt by stdin or file.** Not checked for `agy`; it would remove the limit but keep a
  prompt that is mostly noise.

## Tests

`tests/test_evidence.py` runs a real `unittest -v` sample with every kind of result, and checks that
similar lines from other tools stay. The sample includes tests that print `ok` and then fail.
