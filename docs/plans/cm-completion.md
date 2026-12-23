# cm-completion skill

Manual manager change. Requested by the owner in a chat session on 2026-12-08 and
implemented by a dispatched DeepSeek worker (`docs/policies/skills.md`, "Manual
manager changes"). Adds one project skill; no manager code changes.

**Goal:** give Claude a checklist it must satisfy in the done phase, before a Linear
task's Done status is enqueued or a governance PR is confirmed with `review-confirm`.
It makes completion depend on provider merge facts, the Codex App approval and merge at
the accepted head, merged-commit correspondence, checks rerun on the merged commit, and
Claude's own recorded acceptance. A GitHub merge notification alone never completes a
task.

**Non-goals:** a new workflow gate in `contract_master/`; replacing Antigravity's
verification or the Codex App's merge; loading rules into DeepSeek or Antigravity (they
do not load skills, so those rules stay in plans and AGENTS.md).

## Approaches

1. **Chosen: project skill in `.claude/skills/cm-completion/`.** Versioned and
   reviewed next to the policy it repeats, loads only in the done phase, and can carry
   the evidence table Claude must fill.
2. More text in AGENTS.md. Rejected: loaded on every turn, and the done gate is one
   phase among six.
3. A generic completion or verification skill from a public plugin. Rejected: none
   knows this repository's `d3hl-codex`, `merge_receipt` or `review-confirm` rules,
   and `superpowers:verification-before-completion` alone does not name them.

## Steps

1. Test first: `tests/test_skill_cm_completion.py` asserts the skill exists, has
   `name: cm-completion` and a `description` starting "Use when", stays under 500
   lines, and names each rule it must cover (including `author: claude`, `d3hl-codex`,
   `squash`, `rebase`, `merged commit`, `accepted head`, `CHANGES_REQUESTED`,
   `worker_done`, `outbox`, `review-confirm`, `verification-before-completion` and
   `docs/policies/workflow.md`). It fails before the skill is written.
2. Write `.claude/skills/cm-completion/SKILL.md` from `docs/policies/workflow.md`
   (Phase gates step 6 and Governance PRs), `docs/policies/superpowers.md` (done row),
   `docs/contracts/v1.md` (completion and governance-completion) and the
   `complete`/`confirm-merge`/`review-confirm` checks in `contract_master/manager.py`
   and `contract_master/governance.py`.
3. Run `python3 -m unittest discover -s tests -v`.
4. Open a PR; it merges under the governance rules.

## Review corrections (2026-12-08)

Claude's review of the first draft against `manager.py` (`confirm_merge`, `complete`)
and `governance.py` (`confirm`) found two errors, fixed test-first at the owner's
request:

1. Completion evidence must copy the stored `merge_receipt` (from `confirm-merge` or
   `review-merge`). The manager refuses evidence that differs from it, so a hand-built
   `gh api` read is now a cross-check only. The test requires `merge_receipt`,
   `confirm-merge` and `review-merge`.
2. `complete` queues the Linear Done status itself, and `review-confirm` sets `done`,
   so the separate "Enqueue Done" step and checklist row were removed. The test forbids
   that wording.
3. Missing governance receipt recovery now directs Claude to `review-merge KEY --live`
   with the active lease (or escalation for human merges) rather than `confirm-merge`,
   which handles Linear tasks only (`manager.py` `confirm_merge`).
4. Human veto checks in Step 3 and Checklist Row 6 now match `contract_master/github.py`
   (`latest_reviews` + `human_veto`): no human reviewer's latest non-comment review
   across the PR may be `CHANGES_REQUESTED`, regardless of head or other approvals.
5. Squash and rebase correspondence in Step 5 and Checklist Row 4 now compare explicit
   diff ranges (`<merge-base>..<accepted-head>` vs `<merged-commit>^..<merged-commit>`
   or `<base-before-merge>..<merged-commit>`) or the expected integration tree on the
   recorded base so unrelated base commits do not cause false failures.

## Settled (owner, 2026-12-08)

These replace the three questions the first version left open. Review correction 5 is
superseded by ruling 1.

1. **Correspondence proof.** The Codex App always squashes (`github_app.py` `merge`
   defaults to `method="squash"`; `merging.py` `_merge`, used by `codex-merge` and
   `review-merge`, passes no other). The merged commit must have exactly one parent,
   and `git merge-tree --write-tree <merged>^ <accepted-head>` must print the same tree
   as `git rev-parse <merged>^{tree}`. Both tree IDs are evidence. Anything else is a
   Fail and is escalated. A merge commit no longer passes: completion already requires
   the Codex App as merger. The proof establishes content correspondence, not the merge
   method, and no separate squash detector is added.
   Verified with git 2.52.1: the trees match on the Codex App squash merges of PRs 80,
   82, 84, 86, 95 and 96. In a scratch repository they also match for a squash onto a
   moved base and for a two-commit rebase, differ for an altered squash, and a conflict
   exits 1.
2. **Checks after the merge.** Only registry check IDs count, rerun on the merged
   commit: the task's `required_checks` (`manager.py` `_checks`, called by `complete`)
   or the governance `checks` snapshot (`governance.py` `confirm`). GitHub
   branch-protection status checks gate the merge. After it they are informational: a
   failing one on the merged commit is a HOLD, an absent one is N/A, and a pending one
   (queued or in progress) is a HOLD until it finishes; then it is judged as failing
   (HOLD) or passing. They never replace the registry checks.
3. **Hand-merged governance PR.** No new command. A record escalated to a human stays
   `escalated`, final for automation (`governance.py` `intake`; `workflow.md`,
   Governance PRs). After a hand merge `review-confirm` is never run and the checklist
   is N/A. `review-refresh` refuses a base that moved outside the governance path
   (`governance.py` `refresh`), so a person updates the checkout.

Test first: `tests/test_skill_cm_completion.py` asserts the wording of each ruling in
the skill and forbids the old diff-range comparisons.

## Follow-up after PR 112 (owner, 2026-12-08)

CodeRabbit noted on PR 112 that the coordinator turn never named this skill, so
`review-confirm` or `complete` could record Done without applying its gate. The manager
reads registry check results, not GitHub statuses. The owner approved one follow-up
with that fix and the pending-check HOLD in ruling 2.

1. Test first: `tests/test_docs.py` requires the coordinator prompt to apply
   `cm-completion` before both commands and to run them only on COMPLETE;
   `tests/test_skill_cm_completion.py` requires the pending-check wording.
2. Edit `docs/operations/coordinator-prompt.md`. A HOLD for a pending check alone is
   recorded in HANDOFF and checked again next turn, with no new poller or escalation.
3. The gate stays in the prompt and skill; no manager code changes.

## Follow-up after PR 113 (2026-12-09)

CodeRabbit's review of PR 113 found one major and two minor errors. Docs and tests
only; no manager code changes.

1. **Circular verdict (major).** COMPLETE needed every checklist row, but row 8 passes
   only after `complete` or `review-confirm` has run, and the coordinator prompt runs
   them only on COMPLETE. The verdict now gates on rows 1-7. Row 8 is checked and
   reported after the command; it is not a precondition.
2. **Pending statuses.** Pending is any check run status other than `completed`,
   including `waiting` and `requested` (`github.py` `summarize_checks`). This widens
   the "queued or in progress" wording in ruling 2.
3. **Governance HOLD route.** `handoff` takes a task ID and ownership token
   (`manager.py` `handoff`), so a governance record cannot use it. A held record stays
   `merged` in `pr_reviews`; `review-scan` skips it (`governance.py` `scan`), so the
   next turn finds it with `review-list` (`governance.py` `list`).

Test first: `tests/test_skill_cm_completion.py` and `tests/test_docs.py` fail on the
circular wording, the narrow pending list and the shared HOLD route.
