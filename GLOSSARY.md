# Contract Master

The language of the contract-master loop: how a Linear issue becomes a task, gets
implemented, verified and merged, and where a person still steps in.

## Repositories

**Home Repo**:
The repository agents start from: it holds the shared instructions and points at the
other repositories. It does not own their code or docs.
_Avoid_: monorepo

**Trusted checkout**:
A clean **Home Repo** checkout whose own `config/registry.json` is in use and whose
`HEAD` matches every governance repository's remote base-branch tip.
_Avoid_: registry checkout, clean checkout (when meaning the full proof)

## Work items

**Task**:
The manager's record of one revision of one executable issue, from planning to Done.
_Avoid_: job, ticket (for the record itself)

**Revision**:
One version of an issue's machine block (repository, base, goal, scope, acceptance,
checks); a changed block is a new revision and supersedes the old task.
_Avoid_: version, edit

**Attempt**:
One implementation by DeepSeek within a task; a task has at most two.
_Avoid_: try, run, retry

**Governance record**:
The manager's record of one governance PR, keyed `<repo>#<number>`; never a task.
_Avoid_: review task, PR task

## Workspaces and checkouts

**Workspace**:
A place in Orca where a person or their agents work, such as a repository or a branch
of it. Strictly clean non-root branch workspaces that are finished or stale may be
auto-removed; dirty, active, root, or folder workspaces stay until their owner decides.
_Avoid_: checkout (for this), worktree (names the git mechanism)

**Task checkout**:
A copy of a repository made to implement, verify or merge one task or governance PR.
It has no purpose once that work is finished.
_Avoid_: workspace, verification folder

## Verification

**Verdict**:
The verifier's judgement of one attempt's output commit: `pass` or `rework`.
_Avoid_: review result, approval

**Finding**:
An observation the verifier reports about an attempt. The current v1
`corrections` field accepts only non-empty strings, and a passing verdict
requires an empty list. D3S-202 plans to distinguish blocking and advisory findings
and allow advisory findings on a passing verdict.
_Avoid_: issue, comment, note

**Correction**:
A blocking finding: work DeepSeek must do before the task can pass.
_Avoid_: fix request, advisory correction

**Advisory finding**:
In the D3S-202 plan, a non-blocking finding recorded in the acceptance comment
that does not require rework.
_Avoid_: nit, advisory correction, suggestion

## Escalation and follow-up

**Escalation**:
A task or governance record entering the `escalated` phase, after which only a person
can act on it.
_Avoid_: using it for provider errors or HANDOFF notes (those are blockers)

**Blocker**:
Something recorded in HANDOFF that stops progress without changing a task's phase,
such as a provider error or quota.
_Avoid_: escalation

**Escalated issue**:
The Linear issue whose task escalated.
_Avoid_: original issue, failed issue

**Follow-up issue**:
A new Linear issue the manager drafts for an escalated task, starting from that
task's last output commit and scoped to its open corrections. Each escalated issue
can have at most one follow-up with its own base and approval, preserving the
original attempt count.
_Avoid_: retry, re-run, new revision

**Carry-over criterion**:
The acceptance criterion the manager adds to every follow-up issue: the escalated
issue's criteria that passed at attempt 2 still hold.
_Avoid_: regression criterion, original criteria

## People in the loop

**Owner touch**:
An action a person takes inside the loop; one of approval, escalation resolution, or
hand merge or close.
_Avoid_: human interaction, intervention

**Approval**:
A person removing `needs-approval` from a Claude-written issue.
_Avoid_: sign-off, review

**Escalation resolution**:
A person acting on an escalated task or governance record.
_Avoid_: unblocking

**Hand merge or close**:
A person merging or closing a task or governance PR outside the Codex App.
_Avoid_: manual merge (ambiguous with `manual` issues)

## Workers and hosts

**Runner**:
A registered dispatch target for DeepSeek work. Only an enabled runner named in the
registry may receive a worker.
_Avoid_: worker, agent (those are what runs on it)

**Worker host**:
The machine a runner's workers execute on, such as `alma-worker` or a worker box.
_Avoid_: server, VM (too specific)

**Workspace box**:
An instabox sandbox created for a person's Orca workspace. It may hold the person's
GitHub Secret.
_Avoid_: box (ambiguous), sandbox (ambiguous)

**Worker box**:
A long-lived instabox sandbox that serves as a worker host for DeepSeek work. It lives
in an instabox org of its own and holds no Secret besides the capped provider key.
_Avoid_: box (ambiguous), cloud worker (names the idea, not the thing)
