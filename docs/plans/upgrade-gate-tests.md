# Test the upgrade gate's refusals, and derive its frozen flag (D3S-304)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-304](https://linear.app/d3space/issue/D3S-304). Requested by the owner in chat on
2026-12-23, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges. The gate's design stays in
[the host maintenance plan](host-maintenance-bot.md), Part A2.

## Why

All six commits to `scripts/orca_upgrade_gate.py` are from 2026-12-17 and 18 and belong to D3S-192.
The churn is one feature being hardened, not a file that keeps changing. Four of the six changed how
`freeze` and `unfreeze` recover from a failure, so that part is made safer.

1. **`outcome` and `frozen` were paired by hand at nine places**, although the outcome decides the
   flag. A wrong pair could leave the coordinator disabled, or make the gate forget that it froze it.
2. **5 of 10 refusals had no test that fails without them**, among them a list of runs or workers
   that never ends, and a coordinator that does not become disabled.
3. **Two recovery rules were not tested**: a failed save is an error, and "frozen" is saved before the
   coordinator is disabled, so that an interrupted freeze can be undone.
4. **The separate time limit for putting the coordinator back was not tested** in the script's own
   default runner. A wrong limit there leaves the coordinator disabled after slow checks.

## Design

Behaviour does not change: same commands, exit codes, output and state file.

- `FROZEN_AFTER` lists every outcome the gate saves and its flag. `save` and `refuse` take only the
  outcome. A new outcome must be added there: one that is missing stops the command with a `KeyError`.
- The new tests are in `tests/test_orca_upgrade_gate.py`, against its fake host. One runs `freeze`
  with the default runner and checks the deadline of each command.

## Rejected

- **Dropping `frozen` from the state file.** A state file saved by the script on RH3 before this change
  must still be read, and the flag is easy to read by hand after a failed upgrade.
- **A state class for freeze and unfreeze.** It moves the recovery rules without making them simpler.

## Not in this change

Any change to what the gate checks. The gate has not been through a real upgrade yet; that remains the
open acceptance item of Part A2.
