# Workflow and ownership

## Boundaries

| Owner | Responsibility |
|---|---|
| Linear | Requirements, priority, dependencies, acceptance criteria, bounded plans, progress, HANDOFF |
| contract-master | Shared instructions/contracts, registry, pinned context, durable queue, exclusive workspace ownership, recovery, serialized Linear writes |
| Orca | Sole scheduler and coordinator: triage, agent assignment, sequencing, monitoring, escalation; the coordinator turn runs on Claude |
| Claude | Writing Linear issues in a chat session (held by `needs-approval`), code investigation, brainstorming, design, planning, completion decision |
| DeepSeek | Scoped implementation, tests, requested corrections |
| Antigravity | Independent verification of tasks and governance PRs (`antigravity-verify`, judging the manager's check results and CodeRabbit's comments as data) |
| Codex App (`d3hl-codex`) | Posts `codex-verification`, approves and merges the exact verified head; a GitHub App, independent of any Codex subscription |
| CodeRabbit | Advisory PR review; its unresolved comments are verifier input, not a gate |
| Human | Approves Claude-written Linear issues by removing `needs-approval`; handles escalations only (unresolved verification, provider errors, scope disputes); may veto a PR by requesting changes |
| OrcaUP swap | Orca app and skills on the coordinator host (RH3), each version started by the owner, only after `scripts/orca_upgrade_gate.py` passes and freezes the coordinator ([gate and swap steps](../operations/orca.md#orca-upgrades-on-rh3)) |
| Target repository | Product implementation, tests, architecture, product docs and API contracts |

The manager records eligibility and state; it has no timer, background poller,
agent event loop or independent dispatch process. An Orca automation invokes the
coordinator. Only explicitly registered project/repository pairs participate.
Feature parents remain tracking items; children have independent identities and
Linear dependency relations. Never bulk migrate historical issues.

## Intake

Use existing Orca Linear reads. A notification is a hint to fetch the **current
full issue**, including HANDOFF/comments, children and relations. Never execute an
event payload directly. The same full project reconciliation runs on Orca's
schedule; it includes waiting and closed issues so dependency changes and missed
notifications are observed. No watermark may skip waiting dependencies. Foreign
project dependencies may be read for readiness, but cannot launch tasks.

Triage requires explicit goal, scope, acceptance, registered check IDs, repository
and full base commit. [Issue template](../templates/issue.md) specifies the machine
block and names the Linear templates (Executable Task, Feature Parent, Bug Report)
that carry it. Unstructured/incomplete issues receive a missing-information comment and
remain unqueued; Orca/Claude should propose clarifications, never invent them.
Existing project labels/states are preserved. Human-written issues need no approval
label. An issue carrying `needs-approval` is held: no task, no missing-information
comment, outcome "Awaiting approval"; adding it back holds a queued task. Removing it
again resumes the same task when the machine block is unchanged; a changed block is a new
revision, which supersedes the old task. See
[Claude-written issues](#claude-written-issues). Tracking parents
(issues with children) and manual/ops issues (`manual` label, or `type:ops` without a
`contract-master` block) also stay unqueued without a `TRIAGE:` comment. Closed issues
and unmet dependencies stay unqueued. Unknown dependency shapes and partial provider
reads fail closed. Use `python3 -m contract_master validate-issue <IDENTIFIER>` to
check an issue's block, `repo:` label, scope, and checks read-only before removing
`needs-approval`. For a `manual` issue, reading it is enough: it has no block to check.

### Claude-written issues

Requests usually start in a chat with Claude. A person may still write an issue
directly; such an issue needs no approval label. In a chat
session (never while a coordinator turn holds the turn lease—the shared guard blocks
Linear writes in every Claude session in this checkout during an active lease,
including a person's chat session on the coordinator host)
Claude may create and edit Linear issues directly with the Linear tools: readable
description, the machine block, repository label, parent/child structure and
blocking relations. Claude first checks for an existing matching issue, writes each
issue in the layout of the Linear **Executable Task** or **Feature Parent**
template (a **Bug Report** is turned into an Executable Task; see the
[issue template](../templates/issue.md)), fills the
machine block only with what the person settled in the chat (open points are asked,
not guessed), adds `needs-approval` to every issue it creates, and gives the person
the issue link. Claude runs `validate-issue` before giving the link. An issue for a
[manual manager change](skills.md#manual-manager-changes) carries `manual`, has no
machine block and skips `validate-issue`, which would refuse it. When
`validate-issue` warns that the issue has more than 6 acceptance criteria, Claude
proposes a split to the person first. The warning is advice: it never blocks intake.
When the issue's project has an open milestone that fits the work, Claude sets it and
names it to the person; otherwise it leaves the milestone empty.
A milestone is planning metadata: the manager does not read it, it is not part of
the task revision, and setting or changing it alone needs no `needs-approval`.
Claude never creates a milestone or sets a target date unasked. If the team has no `needs-approval` label yet, Claude creates it
(issue label, team scope) before writing the first issue; no other setup is needed. When Claude edits the description or machine block of an existing
issue, it adds `needs-approval` back in the same change, so no edit runs unread.
Claude never removes `needs-approval`. Removing it is the person's one-click
approval; the next reconciliation triages the issue as usual. The approval covers
the issue as it reads when the label is removed, not a stored revision. All
workflow writes (plans, comments, status, Done, HANDOFF) still go only through the
manager outbox.

Task revision hashes repository, base, goal, scope, acceptance and check IDs.
Comments, labels, worker updates and manager status updates cannot create a new
revision. Dependency/status changes reconsider readiness with the same identity.
A material revision fences the old task; settle its Orca worker before superseding
and planning the new revision. One active revision per issue is enforced in SQLite.

## Phase gates

1. **planning:** Claude reads the issue, latest HANDOFF (or records verified absence),
   local AGENTS.md and entry points, pinned guidance and relevant code, explores
   design options, then records a bounded plan (`author: claude`) and investigation
   evidence in Linear. No extra plan approval.
2. **ready → implementing:** validate runner identity and capabilities, immutable
   context, scope, dependencies and workspace ownership. Persist request identity
   before an Orca mutation. DeepSeek receives the complete plan, attempt number,
   scope, acceptance, check IDs, bundle reference and prior corrections.
3. **verifying:** collect DeepSeek's result; the manager runs the registry checks at
   the exact output commit (`inspect-checkout`) and Antigravity independently reads
   the actual diff and judges each criterion. Every verifier finding carries a
   severity: a string or a `blocking` finding is a correction, and so is an `advisory`
   finding whose text contains a word from `BLOCKING_WORDS`
   (`contract_master/manager.py`); any other `advisory` finding is not, and only
   corrections cause rework. Implementation check completion moves Linear to In Review;
   failed checks remain in verification until the verifier records actionable rework.
   In Review does not mean accepted. Once an output commit exists, `open-pr` pushes it
   to the `task/…` branch and opens the PR as the PR-opening App (`d3hl-orca`) with
   `Related to <issue>`; never as the Codex App, because an App cannot approve its own
   PR.
4. **rework:** send the blocking corrections, with concrete file/behavior/test
   changes, to DeepSeek. A rework verdict always needs a correction. When every
   criterion and check passed and no finding is a correction, rework is refused and
   the coordinator never raises a finding to make it pass. When a criterion or check
   failed, the coordinator raises an advisory finding to blocking only if its text
   names that failed criterion or check. When no finding names it, the coordinator
   does not raise an unrelated one: it reruns the verifier for corrected output, or
   escalates. Advisory findings that are not corrections never trigger rework on
   their own; they are recorded and go into the final acceptance comment. Two total
   implementation attempts, including the initial attempt. A second unresolved
   verification escalates to a human. Never reset the counter by creating a new task
   for the same revision. An escalated task stays `escalated`; its follow-up issue
   (drafted by `draft-followup`) carries the goal on.
5. **awaiting_review:** Antigravity verification passed. `codex-merge` acts as the
   registered Codex App identity (`merge_identity`): it posts the `codex-verification`
   check, approves the exact verified head and merges with that `sha`, then runs the
   read-only merge gate. Each step is recorded and skipped on rerun if already done.
   A moved head returns the task to verification; an unmergeable PR stops for
   escalation. No human approval is required, but a human's latest change request
   blocks completion and escalates. Any new head invalidates the verdict and
   provider merge receipt. Observe actual head before using verification. A material
   scope change never returns a task to planning: it is a new revision, so the old task
   is settled and superseded and a new task plans it. That needs a machine-block revision
   not used before.
6. **done:** Claude reads provider merge facts, confirms the Codex App's approval at the
   accepted head and the Codex App merger, inspects correspondence (including
   squash/rebase), reruns required checks against the merged commit, and records
   final acceptance (`author: claude`). Only then enqueue Done. A GitHub merge
   notification alone is insufficient. When the merged commit's tree equals the
   accepted head's tree, the rerun is skipped: the passing verification checks at the
   accepted head count instead. The manager compares both trees in Git itself
   (`complete --workspace`); a tree claim in the evidence never counts. When a completed
   task is a linked follow-up and its base is the escalated output commit, its verified
   head descends from it and its passing verification holds the carry-over criterion,
   `complete` also enqueues a completion comment and Done for the escalated issue, and
   `close-escalated-pr` closes the escalated PR unless its head moved after escalation
   or it is reopened (read back after the close), which a person then handles; otherwise both stay as they are and the reason goes to
   HANDOFF.

Orca task settlement and product acceptance are separate. `worker_done` settles an
Orca attempt; it does not mark Linear Done. The coordinator checks both identities,
then reuses/releases the settled worker according to Orca's documented lifecycle.

## Governance PRs

A person may open a bounded registry/documentation PR for a repository that
registers an enabled `governance_review` block. The coordinator discovers open PRs
with one `review-scan` step from its clean `main` checkout; there is no extra
scheduler, timer or poller. Each PR becomes a dedicated `pr_reviews` record keyed
`<repo>#<number>`, never a task and never a Linear write. The record binds the
repository, PR number, author, trusted base SHA, merge-base SHA, exact head SHA,
changed files, structured registry changes, derived criteria and the check argv
snapshotted from the trusted base registry. A registry-changing PR is evaluated
against the registry at its merge base, not the current base branch; if the trusted
base changed the same field since that point, the record is ineligible and the PR
must be rebased. PR titles, bodies, labels and the PR's own registry content never
grant eligibility, authors, paths, checks or commands. The `owner-merge` label can
only remove eligibility, never grant it: a PR labelled `owner-merge` is ineligible
("Owner merges this PR"), so the person who plans to merge it by hand gets no review
or merge racing them. Removing the label
makes the PR eligible again on the next `review-scan`.

The manager runs the snapshot checks at the exact head (`review-inspect`), Antigravity
reviews the actual diff, and the coordinator records criterion/check evidence
(`review-verify`). A moved
head or base resets the record to `verifying` and discards verdicts and merge
steps. `review-merge` acts as `d3hl-codex`: post `codex-verification`, approve the
exact head, merge with that `sha`, and confirm read-only; it is a dry run unless
`--live` and the existing activation gates hold. A human's latest
`CHANGES_REQUESTED` vetoes and escalates; an unmergeable PR also escalates. An
escalated record is final for automation: later heads or rebases never re-open it,
and a person must merge or close the PR by hand. Claude runs `review-confirm` on the
merged commit before the record is `done`; as for tasks, the snapshot checks are not
rerun when the merged tree equals the verified head's tree (`review-confirm --workspace`). Changes to `governance_review` itself and
every registry field outside the registered `registry_fields` stay human-merged.

### Dependency PRs

A product repository may register an enabled `dependency_review` block. `review-scan` then
also records the Renovate App's open PRs there, and they follow the same `review-*` steps
and gates as a governance PR, with no task and no Linear write. A PR is eligible only when
its author is a registered Bot, its branch starts with `renovate/`, every changed file is in
`allowed_paths` (manifests and lockfiles), and GitHub itself signed every commit as that
Bot's. A person's commit, another author or any other file leaves the PR to a person. PRs by
anyone else in that repository get no record. Renovate cannot act on corrections, so the
first "changes" verdict escalates. Changes to `dependency_review` itself stay human-merged.

## Trust

The manager API is **coordinator-only**. Workers return JSON and artifacts; they do
not receive manager ownership tokens, database write access, Linear credentials or
permission to call trusted completion APIs. `author: claude`, `author: antigravity` and
`author: codex` (earlier records) are data assertions, not authentication. The trusted coordinator supplies role provenance. File scope
validation is a gate, not an OS sandbox; live runners must constrain writable
workspace and mount the shared bundle read-only. Registry changes require review.
