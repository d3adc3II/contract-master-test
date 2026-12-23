# Reuse verification checks when the merged tree matches (D3S-198)

Manual manager change, I-3 follow-up. The owner decided on 2026-12-12 to skip the
merged-commit check rerun when the merged tree matches the verified tree, and
approved D3S-198 the same day. Implemented by Claude in that chat session
(`docs/policies/skills.md`, "Manual manager changes"). The change touches code
outside `governance_review.allowed_paths`, so a person merges it.

**Goal:** the done step does not rerun the registry checks when the merged commit has
the same tree as the commit that passed verification. The checks already passed on
that exact content.

**Non-goals:** skipping the rerun when the trees differ, even if only the base moved;
any change to how verification runs checks. **Anti-goals:** accepting a tree claim
from Claude's evidence; reusing check results that failed or are bound to another
commit; loosening the merge receipt, merger, correspondence or branch-protection
rules.

## Approaches

1. **Chosen: the CLI computes the trees, the manager decides.** `complete` and
   `review-confirm` take an optional `--workspace`. With it, the CLI runs
   `git rev-parse --verify` for both commits and both trees in that checkout and
   passes the result to `Manager.complete` and `Governance.confirm`. The evidence
   file cannot carry a tree claim, because both schemas set
   `additionalProperties: false`. A commit ID fixes its tree, so any checkout that
   holds both commits gives the same answer.
2. Rejected: Claude records tree IDs in the completion evidence. Evidence is data,
   not proof (workflow: Trust), so the manager would have to recompute them anyway.
3. Rejected: a separate `tree-match` command that stores a flag. It adds a stored
   state that could go stale between that command and `complete`.

## Design

- `evidence.tree_match(workspace, accepted, merged)` returns
  `{accepted_commit, accepted_tree, merged_commit, merged_tree}`. Each commit must
  resolve to itself. Any git failure raises `ContractError` (fail closed).
- `evidence.merged_checks(evidence, required_ids, stored_checks, trees)` is shared by
  both paths:
  - The check-ID set must equal the required set (task `required_checks`, governance
    `checks` snapshot).
  - All checks bound to `merged_commit` and passing: the existing path; returns
    `None`.
  - Otherwise, reuse needs `trees` whose commits are the evidence's accepted and
    merged commits and whose two tree IDs are equal. Every evidence check must
    equal the stored verification result with the same ID, be bound to
    `accepted_commit` and have passed. Returns `trees`, which the manager stores as
    `checks_reused` in the completion record (and the task's COMPLETION comment).
  - Anything else is refused.
- Stored results: task `verification.checks` (bound to `reviewed_commit`, which
  equals the accepted `output_commit`); governance `verification.checks` (bound to
  `head_sha`, the accepted commit).
- Unchanged: merge receipt and merger checks, the `cm-completion` correspondence
  rows, branch-protection HOLD rules, exact-SHA binding. The completion schemas keep
  their shape; the manager adds `checks_reused` after validation.

## Steps (test first)

1. `tests/test_evidence.py`: `tree_match` on a real repository: equal trees, different
   trees, an unknown commit (raises).
2. `tests/test_workflow.py` and `tests/test_governance.py`: completion with reused
   checks succeeds when the trees match; refused when the trees differ, without
   `trees`, with failed or stale or incomplete results, or with results that differ
   from the stored verification. The merged-commit path still works.
3. `tests/test_cli.py`: `complete --workspace` passes trees computed from git.
4. Implement in `evidence.py`, `manager.py`, `governance.py`, `__main__.py`.
5. Docs: `docs/policies/workflow.md` (Phase gate 6, Governance PRs),
   `docs/contracts/v1.md`, `.claude/skills/cm-completion/SKILL.md` row 6.
6. `python3 -m unittest discover -s tests -v`.
