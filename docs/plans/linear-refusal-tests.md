# Test every refusal of the Orca and Linear adapters (D3S-302)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-302](https://linear.app/d3space/issue/D3S-302). Requested by the owner in chat on
2026-12-23, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

`adapters.py` serves three jobs that change for their own reasons: calling Orca, deciding which
Linear issues to queue, and sending outbox entries to Linear.

1. **11 of 30 refusals had no test.** One is an unreadable receipt after creating an issue: the issue
   may exist, so it must never lead to a second create. Another ends a listing that has no next page
   to ask for.
2. **Conditions that keep something from running were not tested**: a disabled or simulated runner
   gets no worker command, and Orca is never Linux's screen reader, which is also called `orca`.
3. **Each rule that holds an issue repeated the same three lines** in `Intake._triage`.

## Design

Behaviour does not change: same commands, order, results and refusal texts.

- `hold_reason(full)` names why triage leaves an issue alone, or `None`. `_triage` acts on it in one
  place. The order stays: needs approval, tracking parent, manual or ops.
- `tests/test_linear_refusals.py` covers the refusals and conditions above. Its fake Orca stops a
  listing that does not end, so a broken end fails the test instead of filling the memory.

## Rejected

- **Splitting the file by job.** It moves code without making a change cheaper today. If the outbox
  part keeps growing, `LinearTransport` is the part to move out.
- **Telling a person in `validate-issue` that an issue is held.** `hold_reason` makes it easy, but it
  changes the command's output.

## Not in this change

How long `reconcile` takes (Beads `contract-master-cu9`): it reads every listed issue in full.
