# Preflight in the precheck holds the turn lease (D3S-266)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-266](https://linear.app/d3space/issue/D3S-266). Owner chose this design on 2026-12-19.

> **Correction (2026-12-20, [D3S-283](precheck-lease-claim.md)):** runs 910 and 911 were not
> stranded. Their transcripts show both resumed when preflight finished, about 8 minutes later,
> and ended as idle with no lease held. Orca records a manual run as `completed` at the agent's
> first pause. The change still stops scheduled turns from running reconcile twice. Step 3 of the
> design is replaced by `turn-claim`.

## Why

On 2026-12-19 manual runs 910 and 911 ended as `completed` in Orca while their output still
said "preflight is running in the background". Nothing later was recorded. The lease expired
about an hour later, and no outbox rows, Linear updates or commits followed. The working
hypothesis is that the agent ended its turn after starting `preflight --hold` in the
background, so nothing read its result. The turn log is not visible, so this is inferred
from those runs, not confirmed.

Today the precheck runs `preflight` without `--hold`, which discards its output and releases
the lease. The agent then runs `preflight --hold` itself, in the background. Reconcile runs
twice, and the second run is the one that gets stranded.

## Design

1. The precheck's last step runs `preflight --hold`. It writes the result to
   `~/.local/state/contract-master/preflight-hold.json` through a `.part` file and a rename,
   so a reader never sees partial JSON. The old file is deleted first, so a stale result
   cannot be read. An idle result (exit 3) still fails the precheck, and the lease is
   released by `preflight` itself.
2. When preflight finds work, it keeps the lease, and the agent starts with that lease held.
3. The coordinator prompt tells the agent to read `preflight-hold.json`, take its `lease`
   and results, and not to run `preflight --hold` again. The agent runs `preflight --hold`
   itself only when that file has no lease.

## Trade-offs

- The precheck timeout is 600 s, Orca's cap. An idle preflight measured 447 s. A work
  turn runs reconcile (7 to 8 minutes), so the margin is thin. Measure it on ntnsg-rh3
  before the live edit.
- If the agent never starts after a work result, the lease expires after 60 minutes, which
  blocks the next tick for up to an hour. Owner accepted this.

## Not in this change

The live Orca automation is edited only after the PR merges, with the owner's go-ahead.
Its `notes` field records that edit when it happens.

## Tests

`tests/test_coordinator_precheck.py` pins the precheck and prompt wording: the precheck holds
the lease, writes the result atomically, keeps the idle skip, and the prompt reads the result
file instead of running `preflight --hold` again.
