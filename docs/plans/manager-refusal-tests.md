# Test every refusal in `manager.py` (D3S-297)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-297](https://linear.app/d3space/issue/D3S-297). Requested by the owner in chat on
2026-12-22, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

1. **A refusal could disappear unnoticed.** Each `raise` in `manager.py` was replaced with `pass`, one
   at a time, and the tests that reach it were run. For 23 of 70 no test failed: 20 were never
   reached, and 3 were reached by a test that passed without them. [D3S-294](manager-untangle.md)
   listed most of these as not covered.
2. **Two values were typed twice.** Intake writes the block reason "Issue is closed" and
   `settle_external` compares it; rewording one would stop every settlement. The limit of two
   attempts was a bare `2` in `prepare_dispatch` and in `verify`.
3. **`_checks` had a gate that never ran.** Both callers passed `require_pass=False`.

## Design

Behaviour does not change: same phases, refusal texts, order of gates, outbox keys and provider
writes.

- New tests in `tests/test_task_refusals.py` pass on the old code too. Most use `refused`, which
  checks the message and that the stored task is unchanged.
- `ISSUE_CLOSED` and `MAX_ATTEMPTS` name the two values. The block reason is stored in tasks and
  named in the coordinator's documents, so its text must stay.
- `_checks` loses `require_pass`. A failed check is still recorded: the verifier judges it.

## Rejected

- **One helper for "own the task, change it, save it".** `_owned` already holds the shared rule, and
  deleting any one save now makes a test fail (`release` had no such test before).
- **One helper for the three ownership deletes.** They are one line each and settle differently.
- **Another refusal text for `_checks`.** "Checks must pass against exact recorded commit" is
  inexact, but refusal texts do not change here.
- **A mutation check in CI.** It would add a tool and a slow step for one module.

## Not in this change

New gates, refusals in the other modules, and `followup.CARRY_OVER`, whose text also names attempt 2:
follow-up issues are recognised by that exact text.
