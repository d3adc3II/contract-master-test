# Check a governance record's head in one place (D3S-296)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-296](https://linear.app/d3space/issue/D3S-296). Requested by the owner in chat on
2026-12-22, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

A write to a governance record is only valid for the head it was decided on. `_step`, `_intent`,
`_mutate` and `_reconcile` each checked that by hand, in the same four lines. None was wrong, but
nothing failed if a new write forgot it. The turn lease had the same problem
([D3S-287](governance-record-fence.md)).

## Design

Behaviour does not change: same phases, refusal texts, order of gates and provider writes.
Public names and signatures stay.

- `Governance._edit(key, head)` is a context manager. It opens the leased transaction, loads the
  record, refuses when its head moved, and yields it. It saves when the block ends and saves
  nothing when the block raises.
- The four methods keep only what they change. `_reset`, `withdraw` and the merge hooks' `stop`
  already go through `_mutate`.

## Rejected

- **Use it in `_GovernanceMergeHooks.authorize`.** That holds a transaction around a provider write,
  changes no record and has its own refusal text.
- **Use it in `verify`, `confirm` and `_withdraw_outdated`.** The first two compare the head with
  their evidence and refuse with their own texts; the last one skips a record instead of refusing.

## Not in this change

The rule "one history entry per head" is still in both `_new_record` and `_observe_escalated`. The
history entries match, but the record's own fields do not: `_new_record` rebuilds them all, while
`_observe_escalated` updates `base_sha` only when the base alone moved. Joining them needs a decision
by the owner.
