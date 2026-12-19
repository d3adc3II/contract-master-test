# Linear integration guard, intake hygiene, and CLI helpers

Manual manager change (see [skills policy](../policies/skills.md#manual-manager-changes)).
Tracks Beads `contract-master-ip6` and `contract-master-nsw`, plus intake/CLI hygiene
observed in `.state/manager.sqlite3` and `.state/coordinator-turn-HANDOFF.md`.

## Design

### Goals

1. **Close coordinator guard bypasses (`contract-master-ip6`):** during a live turn lease,
   `contract_master/guard.py` must block `orca linear` write subcommands even when invoked
   through command wrappers (`env`, `timeout`, `command`, `exec`, `nohup`, `nice`),
   supported executable variables (`$ORCA`, `$ORCA_CLI_COMMAND`, `${ORCA_CLI_COMMAND:-...}`),
   or options placed before the subcommand (`orca linear --json save-issue`).
2. **Intake hygiene:**
   - Guard `adapters.awaiting_approval` against non-list `labels` values and non-dict items
     so `normalize()`'s explicit `"Issue labels missing"` error path still runs.
   - Hold tracking parents (`full.get("children")`) silently before `try:` in `Intake._triage`,
     avoiding `TRIAGE: Tracking parent...` comments on Feature Parents (e.g. `D3S-153`).
   - Skip `TRIAGE: Missing one complete contract-master block` comments on issues carrying
     an explicit manual/ops opt-out (`manual` label, or `type:ops` with no `contract-master`
     block, e.g. `D3S-159`, `D3S-160`).
3. **Single-read `LinearTransport.send`:** reuse the `full` issue payload fetched during
   idempotency `lookup()` when verifying state before `linear status set`, eliminating the
   second `orca.issue()` subprocess call.
4. **CLI helpers:**
   - `python3 -m contract_master flush`: drain the outbox via `Outbox.flush_all` until
     `empty`, `offline`, or `uncertain`.
   - `python3 -m contract_master validate-issue <issue>`: read-only validation of an issue's
     `contract-master` block, `repo:` label routing, base commit, scope, and checks before
     removing `needs-approval`.
5. **Documentation sync:** update `docs/policies/workflow.md`, `docs/policies/superpowers.md`,
   `docs/operations/orca.md`, `docs/operations/pilot.md`, and `docs/operations/coordinator-prompt.md`
   for `needs-approval`, host chat-session turn-lease gating, current automation ID `c0e63d16-…`,
   Orca Linear event triggers, and the new CLI subcommands.

### Non-goals

- Changing outbox per-issue partitioning, `linear_write_unconfirmed` `--write-id` replay, or
  `reconcile()` cross-pass caching (deferred to a separate PR).
- Modifying SQLite schema or `contracts/v1/*.schema.json`.

## Steps

1. Write failing tests in `tests/test_guard.py`, `tests/test_adapters.py`, and
   `tests/test_cli.py` for wrapper/`$ORCA_CLI_COMMAND` guard rules, `awaiting_approval`
   non-list labels, silent tracking parents and manual/ops issues, `LinearTransport`
   single-read status sends, `Outbox.flush_all`, and `validate-issue`.
2. Update `contract_master/guard.py`, `contract_master/manager.py`, `contract_master/outbox.py`,
   `contract_master/adapters.py`, and `contract_master/__main__.py` while keeping all lines
   within `tests/test_style.py`'s 120-character limit.
3. Update `docs/policies/workflow.md`, `docs/policies/superpowers.md`,
   `docs/operations/orca.md`, `docs/operations/pilot.md`, and
   `docs/operations/coordinator-prompt.md`.
4. Run `python3 -m unittest discover -s tests -v` and confirm all tests pass.
