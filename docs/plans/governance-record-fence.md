# Fence governance records in the store (D3S-287)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-287](https://linear.app/d3space/issue/D3S-287). Design agreed with the owner in chat on
2026-12-21. The code is outside `governance_review.allowed_paths`, so a person merges.

## Why

1. **The lease check was a habit, not a rule.** Task writes are checked by `Store.transaction`.
   Governance writes called `_require` by hand, 17 times. None was missing, but nothing failed
   if a new write forgot it.
2. **Phases were unchecked.** Task phases change only through `phases.advance`. Governance
   phases were set directly in nine places, and `governance.PHASES` was never used (removed here).
3. `Governance.get` and `Governance.list` took the write lock to read.

## Design

- `Governance` receives the lease when it is created, not in each method. It opens its own
  `Store` on the same database and sets the lease check there, so every write transaction is
  checked. Without a lease it can only read.
- `Governance._save` compares the stored phase with the new one against
  `governance.TRANSITIONS`. An unlisted change raises `ContractError` and saves nothing.
  Saving without a phase change is always legal. When a scan reads a PR, the refusal
  becomes a `retry` row, so preflight counts it as work. The scan's own `withdraw` only picks
  records whose change is legal.
- `get` and `list` are read-only transactions.

The table is today's behaviour, read from the code and from a trace of the governance tests:

| From | To |
|---|---|
| (new) | `verifying`, `ineligible`, `closed` |
| `verifying` | `awaiting_merge`, `changes_requested`, `escalated`, `ineligible`, `closed` |
| `changes_requested` | `verifying`, `awaiting_merge`, `escalated`, `ineligible`, `closed` |
| `awaiting_merge` | `verifying`, `merged`, `escalated`, `ineligible`, `closed` |
| `ineligible` | `verifying` |
| `closed` | `verifying`, `ineligible` |
| `merged` | `done` |
| `done`, `escalated` | none |

## Rejected

- **Set the check on the store passed in:** preflight ends its lease through that store, so an
  expired lease would make its clean-up fail.
- **Check the table where each phase is set:** a new write could bypass it.
- **Tighten rules at the same time:** a rule that looks wrong gets its own issue.

## Not in this change

`Manager`, the merge hooks ([D3S-178](merge-routine.md)), SQL outside the store, and the
different "open review" rules: a scan still watches escalated records, the brief hides them.
