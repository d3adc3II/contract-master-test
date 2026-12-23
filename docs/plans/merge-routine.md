# One merge routine for codex-merge and review-merge (D3S-178)

Manual manager change, I-3 Wave 2. Design agreed in a chat session on 2026-12-07.
Implemented by Claude in that session (`docs/policies/skills.md`, "Manual
manager changes"). Code outside `governance_review.allowed_paths`, so a person merges.

**Goal:** the task merge (`Manager.codex_merge`) and the governance merge
(`Governance.merge`) run one shared routine, and GitHub's short delay in registering
the `codex-verification` check no longer escalates a clean PR (D3S-166, D3S-167:
405 "Required status check codex-verification is expected", CLEAN seconds later).

**Non-goals:** merging the task and governance state machines or schemas; changing
who approves or merges. **Anti-goal:** a real failing required check (governance
`#70`: 405 "2 of 2 required status checks have not succeeded: 1 failing") merging or
waiting forever without anyone seeing it.

## Decided by the owner

- When the bounded wait ends with a check still pending, the merge stops **without
  escalating** and the next coordinator turn retries it.
- Approach 1 below, backed by an independent Codex and Antigravity review
  (Orca run `run_b169ebb602aa`, 2026-12-07).

## Approaches

1. **Chosen: one function, per-path hooks.** New `contract_master/merging.py` runs the
   shared sequence; each path supplies hooks for its own state. Keeps the two state
   machines apart and fits the package's plain-function style (no ABCs anywhere).
2. Rejected: an abstract `MergeFlow` with two subclasses. Same behavior, inheritance
   without useful specialization.
3. Rejected: share only a wait-and-merge helper. Leaves the duplicated identity,
   veto, check and approve guards, which have already drifted apart.

## Design

### Shared sequence (`merging.run`)

1. Read the PR. If already merged: at the verified head, go to confirmation;
   at another head, **stopped** ("merged at a head that was not verified"). This
   runs before any base check (as governance does today).
2. Head differs from the verified head: **head_moved**. Target branch differs:
   path hook (task: stop "target branch moved"; governance: reset).
3. Path base check hook (governance: base tip equals the recorded base, else reset;
   task: none).
4. Merge identity matches the App; the App did not open the PR; no human
   `CHANGES_REQUESTED` (veto: **stopped**).
5. Post `codex-verification` unless a run with that **name**, this App's id, this
   head and conclusion success exists (`RepoApp.check_runs` unchanged).
6. Approve the exact head unless the App's latest review already approves it.
7. Preflight and merge (below).

Every provider write goes through the path's `authorize` hook, which re-reads head,
target branch, veto (and base tip for governance) and takes the lease/ownership
check, exactly as each `_provider_write` does now. Governance keeps recording its
intent before each write. No sleep happens inside a database transaction.

### Preflight and merge

Reads use the read-only `github.GitHub` reader (`gh api`, owner credentials), so
the merge App needs no new permission and commit statuses become visible:
the PR (`head.sha`, `mergeable_state`, `draft`), all check runs on the head
(paginated, latest per name) and the combined commit status (latest per context).

One monotonic deadline of 60 s covers reads, sleeps and retries; poll every 5 s.
Clock and sleep are injectable.

| PR state | Action |
|---|---|
| `clean`, `unstable`, `has_hooks` | Merge with `sha` pinned. `unstable` means only optional checks failed. |
| `dirty`, `behind`, draft, or an unknown value | **stopped** (unmergeable) |
| `blocked` or `unknown` | Poll again until the deadline |

At the deadline, still blocked: if a **required** check run or status has failed,
**stopped** (the `#70` case); otherwise **waiting**. Required contexts are the union
of the base branch's rulesets (`rules/branches/<branch>`) and classic branch
protection (`branches/<branch>`); `contract-master` uses both, `pve-orchenv` only the
latter (read 2026-12-07). An optional failure never escalates, and unknown required
contexts only wait. (Changed after the final Codex review, which found the first
rule could escalate an optional failure while a required check had not reported.)

The deadline starts when the run starts. After a 405, 409 or 422 the routine sleeps
one poll and reads again before anything else, so a moved head reaches the path's
reset; a second refusal while the PR still reads mergeable stops.

A 405, 409 or 422 from the merge is never retried on its code alone: the routine
re-reads (step 1, 2, preflight table). Merged at the head: confirm. Head moved:
**head_moved**. Mergeable again (including already clean): retry the pinned merge,
through `authorize` again. Blocked: keep polling within the same deadline. Other
errors propagate as today.

### Outcomes

| Outcome | Task (`codex-merge`) | Governance (`review-merge`) |
|---|---|---|
| merged | `merge_steps.merged`, then `confirm_merge` (returns the receipt, unchanged) | step `merged`, then `_reconcile` (record, unchanged) |
| head_moved | `observe_head` (back to verifying) | `_reset` to verifying |
| waiting | stays `awaiting_review`; `merge_steps.waiting = reason`; returns `{"waiting": true, "reason": ...}` | stays `awaiting_merge`; same step and return |
| stopped | `merge_steps.stopped = reason`, `ContractError` (coordinator escalates; `awaiting_review` has no `escalated` exit) | phase `escalated` (final), `ContractError` |

`waiting` exits 0 and never confirms or completes. A later `merged` step clears
`waiting` and `stopped`; `observe_head` and `_reset` clear `merge_steps`. Rerun
safety comes from GitHub's state (existing check, existing approval, merged flag),
not from `merge_steps`.

### Coordinator wording

`coordinator-prompt.md` and `orca.md`: a `waiting` result is not an escalation;
record it in HANDOFF and rerun the merge next turn. The daily schedule means a
waiting PR can wait up to a day; a person may start a turn sooner.

## Tests (first)

- Propagation race: 405 "expected", re-read clean, merge succeeds, no escalation
  (both paths); also blocked for two polls then clean.
- `#70`: blocked to the deadline with a failed required run: stopped/escalated.
- Optional failure: `unstable` merges.
- Status-only failure (combined status failure, check runs green): stopped at deadline.
- Pending past the deadline: waiting, phase unchanged, then the next call merges
  and clears `waiting`.
- Veto, head move, base-tip move during polling; merged at an unverified head.
- Check-run pagination; another successful run from the same App does not skip
  posting `codex-verification`.
- Existing safety tests unchanged; `FakeApp`/fake reader default to `clean`.

## Left to the builder

Exact `reason` strings.

---

# Implementation plan

Executed by Claude in the same session, test-first, one commit per task.

**Architecture:** `merging.run` owns the shared sequence and the wait loop. Each
path passes a hooks object built in its own module, so state changes stay where
they are today. Preflight check status comes from the read-only `github.GitHub`
reader; PR state (`mergeable_state`, `draft`, head, base) comes from `app.pull`.

**Tech:** Python 3 standard library, `unittest`. No new dependency.

## Global constraints

- `POLL_SECONDS = 5`, `WAIT_SECONDS = 60`, one monotonic deadline per run.
- Mergeable: `clean`, `unstable`, `has_hooks`. Wait: `blocked`, `unknown` (also a
  missing value). Anything else, or `draft`: stopped.
- Failed check-run conclusions: `failure`, `cancelled`, `timed_out`,
  `action_required`, `startup_failure`. Failed status states: `failure`, `error`.
- No sleep inside a store transaction or an `authorize` block.
- `merge_steps` never decides whether a write happens; GitHub state does.
- `python3 -m unittest discover -s tests -v` passes after every task.

## Review focus

1. A merge refused while the re-read says mergeable: retried once after one poll;
   a second refusal while mergeable is stopped, so a 422 cannot loop. (Task 2)
2. A run that hits only `unknown` until the deadline returns waiting, never stopped. (Task 2)
3. A check run listed twice under one name: only the latest (highest `id`) counts,
   so a re-run that passed is not a failure. (Task 1)
4. Lease taken over during the wait: the next `authorize` refuses and nothing is
   written. (Task 4, existing test kept green)
5. Already merged at the verified head on the first read: confirm with no writes. (Tasks 3, 4)

### Task 1: Read-only check status and test doubles

**Files:** modify `contract_master/github.py`, `tests/support.py`; create
`tests/test_merging.py`.

**Produces:** `GitHub.checks(repository_url, commit) -> {"pending": [str], "failed": [str]}`
(names sorted). Reads `repos/<r>/commits/<sha>/check-runs?per_page=100&page=N` until
a short page, keeps the highest `id` per `name`; `status != "completed"` is pending.
Reads `repos/<r>/commits/<sha>/status?per_page=100`; per status `pending` is pending.
`FakeReader.checks(repo, commit)` derives the same from `app.runs` (head match) and a
new `app.statuses` list of `{"context", "state", "sha"}`. `FakeApp.pull` returns a copy
with `mergeable_state` defaulting to `clean`; `FakeApp.create_check` adds
`"name": "codex-verification"` and an increasing `id`.

- [ ] Tests `ChecksReaderTests` in `tests/test_merging.py` with a patched
  `GitHub.api`: two pages of runs; a failed run superseded by a later success of the
  same name is not failed; an in-progress run is pending; a status `error` is failed
  and `pending` is pending; non-matching URL raises `ContractError`.
- [ ] Run `python3 -m unittest tests.test_merging -v`: fails (no `checks`).
- [ ] Implement; rerun: passes. Full suite passes. Commit.

### Task 2: `contract_master/merging.py`

**Consumes:** Task 1 reader and doubles.

**Produces:**
`run(app, reader, hooks, *, repo_url, number, head, identity, author, summary, clock=time.monotonic, sleep=time.sleep) -> {"outcome": "merged"} | {"outcome": "waiting", "reason": str}`.
Raises `ContractError` for refusals and stops. Hooks object methods:
`guard(pull)` (path checks on an open PR; resets state and raises when needed),
`authorize()` (context manager around one provider write), `intent(step)`,
`step(name, value)`, `stop(reason)` (records; `run` then raises
`ContractError("... escalate: " + reason)`), `wait(reason)` (records).

Order: identity matches `app.login` (else raise); read pull; merged at `head` →
merged, merged elsewhere → stop "PR merged at a head that was not verified";
`guard(pull)`; self-opened PR → raise; human veto → stop; check (name, app id, head,
success) else `intent("check")` + authorized `create_check`; `step("check")`;
approval else `intent("approve")` + authorized `approve`; `step("approved")`; then the
loop from the design (merge refusals 405/409/422 → sleep one poll, re-read, re-guard,
re-veto; at most one retry while mergeable). At the deadline: blocked with nothing
pending and something failed → stop "Required check failed: <names>"; else
`wait(reason)` and return waiting.

- [ ] Tests `RunTests` in `tests/test_merging.py` with `FakeApp`, `FakeReader`, a
  recording hooks double and a fake clock whose `sleep` advances it:
  clean merges once; 405 then clean merges on the retry with no stop;
  blocked for two polls then clean merges; blocked with a failed run and nothing
  pending until the deadline stops; failed plus pending until the deadline waits;
  `unknown` until the deadline waits; `unstable` merges; `dirty`, `behind` and draft
  stop with no merge call; two refusals while clean stop after exactly two merge
  calls; existing successful `codex-verification` from this App skips `create_check`,
  a successful run with another name does not; merged at head returns merged with
  no writes; no `sleep` happens while an `authorize` block is open.
- [ ] Run: fails (no module). Implement; rerun: passes. Full suite. Commit.

### Task 3: Task path (`codex-merge`)

**Files:** `contract_master/manager.py`, `tests/test_codex_merge.py`.

**Consumes:** `merging.run`.

`codex_merge(task_id, token, app, reader, clock=time.monotonic, sleep=time.sleep)`
keeps its verification and open-PR checks, builds hooks (`guard`: head moved →
`observe_head` and raise; target branch moved → raise; `authorize` =
`_provider_write` + `_authorize_merge`; `intent` no-op; `step`/`stop`/`wait` via
`_merge_step` as `check`/`approved`/`merged`/`stopped`/`waiting`). On merged:
`_merge_step("merged")`, `confirm_merge`, return the receipt. On waiting: return
`{"waiting": True, "reason": reason}`. `_merge_step("merged")` also drops `waiting`;
`observe_head` sets `merge_steps = {}` when the head changes.

- [ ] Tests: replace `test_unmergeable_pr_stops_for_escalation` with
  `test_check_race_405_merges_without_escalation` (405 "Required status check
  codex-verification is expected" once, then merged, no `stopped`) and
  `test_failed_required_check_stops` (blocked plus failed run: `stopped` recorded,
  phase `awaiting_review`); add `test_pending_check_waits_then_next_call_merges`
  (phase unchanged, `waiting` set, second call merges and clears it),
  `test_status_only_failure_stops`, `test_merged_at_unverified_head_stops`,
  `test_observe_head_clears_merge_steps`. Existing tests stay unchanged.
- [ ] Run: new tests fail. Implement; rerun: pass. Full suite. Commit.

### Task 4: Governance path (`review-merge`)

**Files:** `contract_master/governance.py`, `tests/test_governance.py`.

`merge(lease, key, app, reader, read_base_tip, clock=time.monotonic, sleep=time.sleep)`
keeps its phase and verification checks, builds hooks (`guard`: head, target branch
or base tip moved → `_reset` and raise; `authorize` = `_provider_write`; `intent` =
`_intent`; `step` = `_step`; `stop` = phase `escalated` with reason; `wait` =
`_step("waiting")`). On merged: `_step("merged")` (dropping `waiting`), `_reconcile`.
On waiting: return `{"waiting": True, "reason": reason}`, phase `awaiting_merge`.

- [ ] Tests: `test_wrong_app_and_unmergeable_pr` 405 half becomes the race case
  (merged); `test_409_conflict_without_head_move_escalates` sets
  `mergeable_state = "dirty"` on the re-read; `test_409_head_move_...` asserts
  "head moved"; add `test_failed_required_check_escalates`,
  `test_pending_check_waits_without_escalating`, and
  `test_base_move_during_wait_resets`.
- [ ] Run: new tests fail. Implement; rerun: pass. Full suite. Commit.

### Task 5: CLI and coordinator wording

**Files:** `contract_master/__main__.py` (dry-run step lists gain "wait up to 60 s
for checks to settle"), `docs/operations/coordinator-prompt.md` (merge paragraphs:
a `waiting` result is not an escalation; record it in HANDOFF and rerun next turn),
`docs/operations/orca.md` (same line under independent verification),
`tests/test_docs.py` (assert the prompt mentions `waiting`).

- [ ] Doc test first, fails; edit; passes. Full suite passes. Commit, push, open
  the PR with the suite output; a person merges (code outside
  `governance_review.allowed_paths`).
