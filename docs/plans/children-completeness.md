# Children completeness ignores the depth-limit flag (contract-master-v92)

Manual manager change for Beads bug `contract-master-v92`, requested by the owner on
2026-12-15 and made by Claude in that chat session (`docs/policies/superpowers.md`,
"Manual manager changes").

## Problem

Reconcile reports `Provider read failed: Required issue context is truncated` for
D3S-199 on every turn, so the issue never gets a triage comment and its HANDOFF
read fails.

`Orca.issue` (`contract_master/adapters.py`) reads `orca linear issue <id> --full`
(child depth 2) and requires `meta.sections.children.mayHaveMore is False`. In Orca
1.4.308 the children section sets `mayHaveMore` when the cap is reached **or** when
the depth limit is reached with issues on the last level. D3S-199 has three levels
(D3S-199 > D3S-204 > D3S-227/228/229), so the flag is set even though every level
read is complete. Observed on 2026-12-15:

```json
"children": {"returned": 10, "cap": 200, "capReached": false, "mayHaveMore": true}
```

**Goal:** an issue tree deeper than the Orca read depth is read as complete when no
cap was reached.

**Non-goals:** changing the read depth or the `orca` argv; using grandchildren.
**Anti-goals:** accepting a children list that hit the cap; loosening the
comments or relations checks (`hasMore` and `capReached` both stay required).

## Approaches

1. **Chosen: for children, require `capReached is False` only.** The manager uses
   `children` only to know whether the list is non-empty (tracking parent), so the
   direct children are all it needs. Orca sets `capReached` whenever a page had
   more results or the count reached the cap, so `capReached is False` means every
   level read is complete. The list-type check stays.
2. Rejected: read with `--depth 1`. Orca still sets `mayHaveMore` on every leaf at
   the depth limit, so it only moves the failure.
3. Rejected: raise `--depth`. Same problem one level further down, and a larger read.

## Design

- In `Orca.issue`, the children section is complete when `capReached is False`
  (a missing key fails closed). Comments and relations are complete when
  `hasMore is False` and `capReached is False`, as today.
- Tests (`tests/test_adapters.py`), written first:
  - the observed Orca 1.4.308 meta (children `mayHaveMore: true`,
    `capReached: false`, the other sections complete) passes and returns the result;
  - the same meta with children `capReached: true` fails;
  - a children section without `capReached` fails;
  - comments or relations with `hasMore: true` still fail.

## Check

`python3 -m unittest discover -s tests -v`.

## Merge

The change touches `contract_master/adapters.py`, outside
`governance_review.allowed_paths`, so the governance review does not take it and a
person merges it.
