# Claim the precheck's lease once (D3S-283)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-283](https://linear.app/d3space/issue/D3S-283); follows
[D3S-266](preflight-precheck-hold.md) (PR #191). Requested by the owner on 2026-12-20.

## Why

1. **Old lease reused.** The prompt trusted any non-null `lease` in `preflight-hold.json`.
   Nothing clears that file after a turn, and "Run now" skips the precheck, so a manual run
   could reuse a finished turn's lease, or share the lease of a turn still running.
2. **Scheduled turns not recognised.** `contract_master/transcripts.py` saw a turn start only
   when `turn-start` or `preflight` ran inside the session. A turn on the precheck's lease was
   missing from `scripts/coordinator_cost.py` and got no follow-up warning.
3. **Live edit not recorded** in the `notes` of `config/orca-automation.json`.

## Design

`turn-claim` takes the precheck's result exactly once:

1. Rename `preflight-hold.json` to `preflight-claimed.json`. The rename is atomic, so of two
   sessions only one gets the file.
2. Check in the manager database that its lease is the live one, and extend it. A finished,
   expired or replaced lease is refused.
3. Print `{"claimed": true, "lease", "reason", "file"}`; the turn reads the results from `file`.
   Otherwise remove the renamed file and print `{"claimed": false, ...}`; the turn then runs
   `preflight --hold` as before. An unexpected error, such as a locked database, puts the file
   back so the turn can claim again.

The output is short, so `transcripts.py` finds `"claimed": true` in the session and counts it as
a turn start.

If a manual run claims a scheduled turn's lease first, the scheduled session claims nothing, its
`preflight --hold` reports "lease held", and it stops. One session works the turn either way.

## Rejected

- **Delete the file in `turn-end`:** a crashed turn leaves it behind, and it does not stop a
  second session from sharing an active lease.
- **Tell the agent to compare leases itself:** nothing exposes the live lease, and a prompt rule
  cannot be atomic.

## Not in this change

The live Orca automation: its precheck string is unchanged.
