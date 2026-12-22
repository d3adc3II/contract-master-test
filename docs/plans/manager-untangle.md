# Untangle `manager.py` (D3S-294)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-294](https://linear.app/d3space/issue/D3S-294). Requested by the owner in chat on
2026-12-22, from a static-analyzer report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

1. **Functions did several jobs.** `_intake`, `verify`, `open_pr`, `prepare_dispatch`,
   `settle_external`, `complete`, `claim` and `_owned` mixed gate checks, provider steps and
   record updates (9 to 19 independent paths each).
2. **Rules were written twice.** The unmet dependency (`_intake`, `_owned`), the verification
   that permits a merge (`codex_merge`, `_authorize_merge`), the follow-up link (both halves of
   `_intake`) and "same owner and workspace" (both halves of `claim`).
3. **Refusals had no test.** 32 statements were uncovered, most of them refusals.

## Design

Behaviour does not change: same phases, refusal texts, order of gates, outbox keys and provider
writes. Public names and signatures stay.

- `_intake` records the snapshot and picks the outcome. `_hold_reason` says why an issue cannot
  start, `_refresh_task` updates the active task, `_create_task` creates a new one.
- `_unmet` and `_require_verified` each hold one shared rule.
- Checks that read only their arguments are module functions, as in `governance.py`:
  `_check_verdict`, `_check_completion`, `_check_settlement`, `_confirms_settlement`,
  `_publishable`, `_reusable_pull`.
- `prepare_dispatch` asks two questions: is this the registered runner, and are the live gates open.
- `_TaskMergeHooks` takes the task instead of four values from it. Its `authorize` owns the check
  before each provider write; it replaces `Manager._authorize_merge`, which had this one caller.

## Rejected

- **Several files.** The task operations share `_owned`, `_binding` and one transaction each;
  moving them adds an interface and hides nothing.
- **Fewer arguments for `_owned`.** Its 20 callers pass the authority itself: transaction, task,
  token, operation. `allow_blocked` cannot come from the operation: `codex_merge` uses both.
- **Fewer arguments for `codex_merge` and `complete`.** They are public: tests and the CLI use them.
- **`_require_verified` in `complete`.** It also compares the reviewed commit and has another
  refusal text, so it would be a new gate.
- **Batching the loops in `invalidate_issue`, `reconsider` and `export_handoffs`.** Each row is its
  own transaction or its own file; the loops are short and local.

## Not in this change

New gates, `brief.py` (it shares the task record's fields, not code), and the untested refusals of
`pin_context`, `record_plan` and `implementation`.
