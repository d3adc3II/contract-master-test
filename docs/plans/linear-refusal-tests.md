# Test every refusal of the Orca and Linear adapters (D3S-302)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-302](https://linear.app/d3space/issue/D3S-302). Requested by the owner in chat on
2026-12-23, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

`adapters.py` serves several jobs that change for their own reasons. Most commits changed one of
three: calling Orca, deciding which Linear issues to queue, and sending outbox entries to Linear.

1. **11 of 30 refusals had no test.** One is an unreadable receipt after creating an issue: the issue
   may exist, so it must never lead to a second create. Another ends a listing that has no next page
   to ask for.
2. **Conditions that keep something from running were not tested on their own.** A runner that is only
   disabled, or only simulated, must get no worker command. By default Orca must not start Linux's
   screen reader, which is also called `orca`. A status must not reopen a canceled issue.
3. **Each rule that skips an issue repeated the same three lines** in `Intake._triage`.

## Design

Behaviour does not change: same commands, order, results and refusal texts.

- `skip_reason(full)` names why triage does not queue an issue, or `None`. `_triage` acts on it in one
  place. The order stays: needs approval, tracking parent, manual or ops. (`Manager._hold_reason`
  answers another question: why a queued issue cannot start now.)
- `tests/test_linear_refusals.py` covers the refusals and conditions above. Its fake Orca stops a
  listing that does not end, so a broken end fails the test instead of filling the memory.

## Rejected

- **Splitting the file by job.** It moves code without making a change cheaper today. If the outbox
  part keeps growing, `LinearTransport` is the part to move out.
- **Naming the skip reason in `validate-issue`.** It already reports the approval label and a tracking
  parent; adding manual and ops issues changes the command's output.

## Not in this change

How long `reconcile` takes (Beads `contract-master-cu9`): it reads every listed issue in full.
