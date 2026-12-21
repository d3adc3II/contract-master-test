# Give the follow-up issue its own module (D3S-292)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-292](https://linear.app/d3space/issue/D3S-292). Design agreed with the owner in chat on
2026-12-21 (architecture review, candidate 4). The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

1. **One lifecycle, four modules.** ADR-0001's **Follow-up issue** rules live in six methods
   in `contract_master/manager.py` (~220 lines), pure text/block builders in
   `contract_master/followup_draft.py`, a second copy of "is closure pending?" in
   `contract_master/brief.py`, and `followup_of` lookups in `contract_master/__main__.py`.
2. **Circular import.** `followup_draft.py` imports `APPROVAL_LABEL`, `finding_text`, and
   `is_correction` from `manager.py`, while `manager.py` lazily imports `followup_draft` back.
3. **Duplicated pending-closure logic.** `manager._closure_pending` (for token recovery on
   `claim`) and `brief.pending_closures` (for the start-of-turn brief) separately interpret
   `followup_completion`, `pr_closed`, and `left_to_person`.
4. **CLI reaches into `followup_of`.** `__main__.py` reads `task["followup_of"]["task"]`
   and loads the escalated task directly in `completion_ancestry` and `close_escalated_pr`.
5. **Stale glossary tense.** `GLOSSARY.md` still describes **Follow-up issue** and
   **Carry-over criterion** in future tense ("In the D3S-204 plan...").

## Design

- **Glossary (`GLOSSARY.md`)**: update **Follow-up issue** and **Carry-over criterion** to
  present tense.
- **Break the import cycle (`contract_master/contracts.py`)**: move the pure issue and
  finding contract helpers (`LABEL_PREFIX`, `APPROVAL_LABEL`, `MANUAL_LABEL`, `OPS_LABEL`,
  `BLOCKING_WORDS`, `finding_text`, `finding_severity`, `is_correction`, `normalize_finding`,
  `route`, `validate_registered_issue`) into `contracts.py` and re-export them from
  `manager.py` so existing callers and `workflow.md` remain valid.
- **Single module (`contract_master/followup.py`, deleting `followup_draft.py`)**: plain
  module-level functions owning the pure builders, the `followups` table, and every
  `followup_*` field:
  - Pure builders: `CARRY_OVER`, `carry_over_criterion`, `passed_criteria`, `team_key`,
    `open_corrections`, `comment_text`, `build`.
  - In-transaction lifecycle (`db`):
    - `link(db, issue_id)` — resolves recorded association or matching delivered draft
      receipt (called by `Manager.intake`).
    - `closure_pending(db, task)` & `pending_closures(db)` — one shared predicate
      determining whether an escalated task's PR closure is still open or handed off while
      owned (called by `Manager.claim` and `brief.pending_closures`).
    - `require_ancestry(task, ancestry)` & `close_on_complete(db, task, evidence, ancestry)`
      — enforces ADR-0001's four closure conditions, queues `FOLLOW-UP COMPLETED` + `Done`,
      and records `followup_completion` (called by `Manager.complete`).
    - `draft(db, registry, task, draft)` — validates scope, corrections, at-most-one and
      no-follow-up-of-follow-up rules, builds and validates the block, enqueues draft and
      comment, inserts into `followups`, and saves `task["followup_draft"]` (called by
      `Manager.draft_followup` after `Manager._owned`).
    - `prepare_pr_close(db, task)` — validates an owned follow-up task and returns the
      escalated PR close target dict (called by `Manager.close_escalated_pr` after `_owned`).
  - Multi-transaction and CLI helpers:
    - `close_escalated_pr(store, target, app)` — comments once with marker, closes if open,
      reads back, and records `pr_closed`, `pr_merged`, or `left_to_person` (called by
      `Manager.close_escalated_pr`).
    - `read_ancestry(read_task, task_id, workspace)` — reads Git ancestry for a linked
      follow-up (called by `__main__.complete`, keeping Git subprocesses outside SQLite
      transactions).
    - `escalated_repo(read_task, task_id)` — resolves `(task, escalated_repo_id)` for a
      linked follow-up (called by `__main__.close_escalated_pr`).
- **Thin callers**:
  - `Manager` keeps `draft_followup`, `close_escalated_pr`, and `complete(..., ancestry=...)`
    as thin delegating seams after ownership checks (`_owned`).
  - `brief.turn_brief` calls `followup.pending_closures(db)` directly.
  - `__main__.py` drops `completion_ancestry` and never inspects `followup_of`.

## Rejected

- **Keeping `followup_draft.py` separate**: leaves a shallow 71-line helper with a single
  caller and preserves the seam that created the import cycle.
- **Stateful `Followup(store, registry)` class**: most operations run inside an open `db`
  transaction held by `Manager` or `brief`, so module-level functions match `merging.py`,
  `brief.py`, and `phases.py` with a smaller interface.
- **Running Git inside `Manager.complete`**: keeping `read_ancestry` outside the SQLite write
  transaction matches `completion_trees` and keeps `Manager.complete(..., ancestry=...)`
  testable without subprocesses.

## Not in this change

Store query consolidation (candidate 6) and any behavioural change to ADR-0001.
