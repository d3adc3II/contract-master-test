# Wait up to 20 minutes for CodeRabbit (D3S-181)

Manual manager change, initiative I-3. Decided by the owner in a chat session on
2026-12-08. Implemented by Claude in that session (`docs/policies/skills.md`,
"Manual manager changes"). Documentation only.

**Goal:** before verifying a task, the coordinator waits up to 20 minutes (was 10)
for CodeRabbit's review on the exact head. The wait ends early at a review, or at a
"Review failed" or "Review skipped" notice. CodeRabbit stays advisory, never a gate.

**Non-goals:** making CodeRabbit a gate; changing how the verifier treats its
comments; governance PRs; any manager timer or poller.

## Evidence

Last 20 PRs in each of contract-master and pve-orchenv: CodeRabbit finished 14
reviews, measured from the later of PR open and the reviewed commit's date to the
review's `submitted_at`: 2.2, 4.8, 5.3, 6.2, 6.3, 8.4, 8.5, 8.8, 11.3, 11.8, 13.5,
16.1, 16.2, 16.4 minutes (median about 8.5). A 10-minute limit drops 6 of them; 20
minutes keeps all. The other 26 PRs closed before CodeRabbit finished. PR #107 was
open 72 minutes without a review, so the wait needs a limit.

## Approaches

1. **Chosen: 20 minutes, ending early.** Costs extra time only when a review is slow
   or hangs; the median task waits about as long as today.
2. Keep 10 minutes. Rejected: loses about 4 in 10 reviews.
3. Wait without a limit. Rejected: a hung review (PR #107) would stall the task.

## Steps

1. Test first: `tests/test_docs.py` asserts that the coordinator prompt and
   `orca.md` state the 20-minute limit and both early-stop notices, and no longer
   the 10-minute one.
2. Update `docs/operations/orca.md` ("Independent verification", step 3) and
   `docs/operations/coordinator-prompt.md`.
3. Note in `docs/plans/replace-codex-with-antigravity.md` that its 10-minute rule
   was replaced.
4. `python3 -m unittest discover -s tests -v`.
