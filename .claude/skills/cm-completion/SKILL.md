---
name: cm-completion
description: Use when Claude is in the done phase for a Linear task or is about to run review-confirm for a governance PR, to prove the Codex App approved and merged the accepted head, that the merged commit matches, that required checks pass on the merged commit, and that Claude records acceptance before Done is enqueued.
---

# contract-master completion

`docs/policies/workflow.md` owns the done gate (Phase gates step 6 and the Governance
PRs section); when this skill and the policy differ, the policy wins. Every claim rests on
evidence read in this turn, or on stored evidence that step 6 lets you reuse. A GitHub
merge notification is a hint, never proof (workflow: Phase gates step 6).
An Orca `worker_done` settles one attempt; it is not product acceptance (workflow:
"Orca task settlement and product acceptance are separate").

## How to confirm completion

1. Read the task or governance record and fix the **accepted head** before any provider
   read. For a task it is the verified output commit; for a governance PR it is the
   recorded `head_sha` (workflow: Phase gates step 5; Governance PRs; v1: completion and
   governance-completion). List the accepted verification's advisory findings in the
   final acceptance comment; never create issues from them.
2. Read the stored provider `merge_receipt`, not the notification. For a task,
   `confirm-merge TASK TOKEN PR_URL` stores it (`codex-merge` runs it); for a
   governance PR, `review-merge` stores it. If there is no receipt, stop and never
   build one by hand: for a task, run `confirm-merge TASK TOKEN PR_URL` first; for an
   eligible governance PR already merged at the verified head, rerun
   `review-merge KEY --live` with the active lease to collect it. It records no receipt
   for a merge by a person (`governance.py` `_reconcile`): escalate. The manager
   refuses completion unless the evidence fields
   `accepted_commit`, `merged_commit`, `reviewer`, `merger` and `pr_url` equal the
   receipt exactly (governance: `accepted_commit`, `merged_commit`, `merger`), so copy
   them from it (workflow: Phase gates step 6; v1: "For completion use confirm-merge").
   A `gh api repos/<owner>/<repo>/pulls/<n>` read of `merged`, `head.sha`,
   `merge_commit_sha` and `merged_by` is a cross-check only; a mismatch with the
   receipt is a Fail.
3. Confirm the Codex App `d3hl-codex` (GitHub login `d3hl-codex[bot]`, the registered
   `merge_identity`) is the latest approval on the exact accepted head, and that no
   human reviewer's latest submitted decision across the PR is `CHANGES_REQUESTED`
   (neither a comment nor a pending review replaces a decision, as in `github.py`
   `Reviews`; another reviewer's approval does not clear an active human veto;
   workflow: Phase gates steps 5-6; Governance PRs).
4. Confirm the merger is the Codex App `d3hl-codex` itself, not a relay account and not
   a person (workflow: Phase gates step 5; Trust).
5. Confirm the merged commit (`<merged>`) corresponds to the accepted head. The Codex
   App always squashes (`github_app.py` `merge` defaults to `method="squash"`;
   `merging.py` `_merge`, shared by `codex-merge` and `review-merge`, passes no other).
   After `git fetch origin <base-branch> pull/<n>/head`, run all three and record the
   output:
   - `git rev-list --parents -n 1 <merged>`: `<merged>` must have exactly one parent
     (two SHAs on the line).
   - `git merge-tree --write-tree <merged>^ <accepted-head>`: must exit 0 and print one
     tree ID.
   - `git rev-parse <merged>^{tree}`: must print that same tree ID.

   Anything else is a Fail and is escalated: another parent count, a conflict or a
   different tree. This proves content correspondence, not the merge method (a rebase
   merge can pass it too); the code above fixes the method, so add no other detector
   (workflow: Phase gates step 6).
6. Compare `git rev-parse <merged>^{tree}` with `git rev-parse <accepted-head>^{tree}`.
   - **Trees equal:** do not rerun. Copy the stored verification `checks` unchanged into
     the evidence (task: `show TASK`; governance: `review-show KEY`; both under
     `verification.checks`, bound to the accepted head) and pass `--workspace` with a
     checkout holding both commits to `complete` or `review-confirm`. The manager reads
     both trees from Git itself (`evidence.py` `tree_match`) and refuses reuse when they
     differ or a result differs from the stored one (`evidence.py` `merged_checks`).
   - **Trees differ:** rerun every registry check ID against the `merged_commit`, not
     the accepted head, with `run-checks TARGET WORKSPACE MERGED_COMMIT` (TARGET is the
     task ID or the governance key) in a clean checkout at that commit, never the raw
     argv: it runs the checks in the verification sandbox. Keep the command and its
     output as evidence.

   Only these count: the task's `required_checks` (`manager.py` `complete`) or the
   governance record's `checks` snapshot (`governance.py` `confirm`), both checked by
   `evidence.py` `merged_checks`. GitHub branch-protection
   status checks gate the merge (`merging.py` `_merge`). After it they are
   informational: a failing one on the merged commit is a HOLD, an absent one is N/A,
   and a pending one (any status other than `completed`, including `queued`,
   `in_progress`, `waiting`, `requested` and `pending`) is a HOLD until it finishes;
   then it is judged as failing (HOLD) or passing. A commit status in state `pending`
   is pending too (`github.py` `summarize_checks`). They never replace the registry
   checks (workflow: Phase gates step 6; v1: completion `checks`).
7. Fill in rows 1-7 of the table below and give the verdict from rows 1-7 (see
   Report). Every row gets **Pass**, **Fail** or **N/A** plus its evidence:
   `file:line`, command output, 40-character SHA or URL. A blank row is an unfinished
   check.
8. Only on a COMPLETE verdict, record acceptance with `author: claude` as the last
   action: `complete` for a task, `review-confirm KEY FILE` for a governance PR. This
   single call is the Done step: `complete` moves the task to `done` and itself queues
   the COMPLETION comment and the Linear Done status in the manager outbox;
   `review-confirm` moves the record to `done` and writes nothing to Linear. There is no
   separate Done write afterwards, and never a direct Linear or PR status write
   (workflow: Phase gates step 6; Governance PRs; skills.md: "Every Linear
   workflow write ... goes through the manager outbox").

   When the completed task is a linked follow-up, `complete --workspace` also closes
   the escalated issue's goal: only if its base is the escalated output commit, the
   verified head descends from it (`evidence.py` `descends`) and the passing
   verification holds the escalated draft's carry-over criterion, the manager enqueues
   a completion comment and Done for the escalated issue and records
   `followup_completion`; `close-escalated-pr TASK TOKEN --live` then comments and
   closes the escalated PR if its head is still the escalated output commit. Otherwise both stay as they are (`closed: false` with the
   reason, which goes to HANDOFF). Never close the escalated issue or PR by hand.

9. Any failure stops completion and escalates; do not run `complete` or
   `review-confirm`. A moved head or base invalidates the verdict and the merge receipt
   (workflow: Phase gates steps 5-6; Governance PRs).
   A governance record escalated to a human stays `escalated`, which is final for
   automation (`governance.py` `intake`; workflow: Governance PRs). If a person then
   merges the PR by hand, never run `review-confirm`: the checklist is N/A for it and
   there is no other completion path. `review-refresh` refuses a base that moved
   outside the governance path (`governance.py` `refresh`), so a person updates the
   checkout.
10. After the command, fill row 8 and report it. Row 8 is not a precondition: it
    describes the command that the verdict allows. If it fails, report it and escalate.

## Checklist

| # | Rule | Passes when... | Evidence |
|---|---|---|---|
| 1 | Provider receipt, not the notification | a stored `merge_receipt` exists (from `confirm-merge` or `review-merge`), its `accepted_commit` is the accepted head, the evidence copies its fields exactly, and a `gh api` cross-check agrees | receipt JSON and `gh api` output |
| 2 | Codex App approval at the accepted head | the latest approval is `d3hl-codex` (registered `merge_identity`) and its `commit_id` equals the accepted head | review JSON: login, state, `commit_id` |
| 3 | Merger is the Codex App | `merged_by` is `d3hl-codex` (`d3hl-codex[bot]`, type `Bot`); no relay or person merged | `merge_commit_sha` and merger JSON |
| 4 | Merged commit corresponds | `<merged>` has exactly one parent, and `git merge-tree --write-tree <merged>^ <accepted-head>` exits 0 with the same tree as `git rev-parse <merged>^{tree}` | the parent line and both tree IDs |
| 5 | Checks on the merged commit | every registry check ID (`required_checks`, or the governance `checks` snapshot) ran against the merged commit (`commit` equals it) and passed, or the merged and accepted trees are equal and the evidence copies the stored passing verification checks, and no branch-protection status check on it is pending or failing | per-check id, commit, `passed`, command tail, or both tree IDs when reused; pending or failing branch-protection checks, if any |
| 6 | No human veto | no human reviewer's latest submitted decision across the PR is `CHANGES_REQUESTED` (per reviewer, regardless of head or other approvals; a comment or pending review is not a decision) | review list: login, type, state, `commit_id` |
| 7 | Settlement is separate | `worker_done` is treated as Orca settlement only, never as acceptance | Orca receipt or task state |
| 8 | Acceptance is the last action | checked after the command, never before it: `complete` or `review-confirm` with `author: claude` evidence ran only on a COMPLETE verdict; no separate Done write and no direct Linear write followed | command output and the task or record phase `done` |

## Report

Report in this order:

- **Target:** task id or governance key, accepted head, merged commit, PR URL.
- **Provider receipt:** the stored `merge_receipt` fields, then the `gh api` cross-check
  command and its `merged`, `head.sha`, `merge_commit_sha`, `merged_by`.
- **Checklist:** the filled table, one row per rule with its evidence.
- **Checks on the merged commit:** each check ID with commit, result and command output;
  when reused, both tree IDs and the `checks_reused` record.
- **Correspondence:** the parent line and both tree IDs, with their commands.
- **Verdict:** **COMPLETE** only if rows 1-7 are each Pass or N/A; otherwise **HOLD**
  with each Fail as a finding and the escalation. A pending check alone is a HOLD
  without a finding or escalation: check it again when it finishes. A deadline or an
  Orca `worker_done` changes nothing.
- **Acceptance:** after a COMPLETE verdict and its command, row 8 with its evidence.
  Row 8 is not a precondition of the verdict. On HOLD it is N/A.
