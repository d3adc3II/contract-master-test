# Orca's own plugin folder in the alma-worker probe (D3S-317)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-317](https://linear.app/d3space/issue/D3S-317). Requested by the owner in chat on
2026-12-24. The code is outside `governance_review.allowed_paths`, so a person merges.
Follows [host maintenance](host-maintenance-bot.md), Part A2 (D3S-192).

## Why

The probe of Orca 1.4.319 on alma-worker (Dispatch `ctx_e05d33d87ceb`, 2026-12-24) failed on
`environment` alone; the other 21 checks passed. The only match was `CLAUDE_CODE_PLUGIN_DIRS`, whose
value was one folder: Orca's own agent-view plugin in the worker's data. The check refused every
name that starts with `CLAUDE_`.

The two earlier probes that passed ran as chat workers, this one in a terminal. That is the likely
reason it is new, not the Orca version: 1.4.314 contains the name too. It was not tested.

## Design

`is_credential(name, value)` in `scripts/alma_worker_probe_remote.py` decides for one variable. It excuses
`CLAUDE_CODE_PLUGIN_DIRS` only when the whole value is
`/var/lib/orca-worker/data/Orca/claude-agent-view/<20 hex digits>/orca-agent-view`. A second folder, an
empty value or any other text fails, as does every other `CLAUDE_` name.

The value is compared on alma-worker while the environment is read. A process record keeps only the
answer, so no value can reach the output.

## Rejected

- **Excusing the name alone.** The variable could then carry anything.
- **Dropping the `CLAUDE_` prefix for a list of known names.** A new credential name would pass unseen.
- **Probing with a chat worker only.** The gate should not depend on how Orca opens a worker, and real
  workers may run in a terminal.

If Orca changes the folder's layout, the probe fails again and a person looks at it.

## After the merge

Done on 2026-12-24: a new probe Dispatch passed and was recorded
([evidence](../operations/runner-verification.md#alma-worker-upgrade-probe-evidence-2026-12-24)).
The failed Dispatch is not recorded.
