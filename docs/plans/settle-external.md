# Settle tasks whose PR was merged or closed outside the Codex App (D3S-179)

Manual manager change, I-3 Wave 2. Design agreed in a chat session on 2026-12-08.
Implemented by Claude in that session (`docs/policies/skills.md`, "Manual
manager changes"). Code outside `governance_review.allowed_paths`, so a person merges.
Built on the D3S-178 branch (`d3s-178-merge-routine`, PR #106): both change `manager.py`.

**Goal:** a task whose work landed (or was dropped) outside the manager can settle.
Today `confirm_merge` needs the Codex App as merger, so a task whose PR a person
merged or closed by hand stays active and comes back on every coordinator turn as
blocked "Issue is closed" (D3S-166: pve-orchenv#12 merged by a person after the 405
race; D3S-169: no task PR, its fix landed through pve-orchenv#15).

**Non-goals:** detecting and settling such tasks automatically; changing the
governance path (it already ends in closed or escalated). **Anti-goals:** any path
from this command to Done or a Linear status write; settling a task whose issue is
still open or whose worker may still run; recording evidence nobody checked.

## Decided by the owner

- Add the settle path (removing `needs-approval` from D3S-179).
- The command **checks the evidence against GitHub** and refuses on any mismatch,
  rather than recording it as given (the way `supersede` records its evidence).
- The design below, approved 2026-12-08.

## Approaches

1. **Chosen: a new command ending in `superseded`.** `superseded` is already a final,
   non-Done phase reachable from every active phase, and the next reconcile of a
   closed issue with an inactive task answers "Revision already accounted for"
   instead of "Issue is closed". No phase, intake or schema change.
2. Rejected: reuse `supersede`. It exists for a material revision (`needs_replan`,
   a new revision hash) and replans afterwards; neither holds here.
3. Rejected: a new final phase (`settled_external`). Same effect as `superseded`
   plus a phase-table, schema and reporting change, for a label.

## Design

`python3 -m contract_master settle-external TASK TOKEN EVIDENCE_FILE`, a lease
command (`LEASE_COMMANDS`), calling `Manager.settle_external(task_id, token,
evidence, reader)`.

Evidence (JSON object, exactly these keys, all non-empty strings):
`task_id`, `pr_url`, `state` (`merged` or `closed`), `actor` (GitHub login),
`head_sha` (40 hex), `reason`.

Refuses, writing nothing, unless all hold:

- `evidence.task_id` is the task; the token owns it (`_owned`, `allow_blocked=True`).
- The phase is active and not `implementing` (a DeepSeek worker may still run:
  settle it first). Operation `settle_external` is allowed in planning, ready,
  verifying, rework and awaiting_review.
- `task.blocked == "Issue is closed"`: only work whose Linear issue is closed settles.
- `pr_url` is a PR of the task's registered repository; if the task recorded its own
  PR (`pull_request.url`), the evidence must name that PR.
- GitHub (read-only reader, `GitHub.pull_facts`) agrees:
  - merged: `merged` is true, `merged_by.login == actor`, `head.sha == head_sha`;
  - closed: `state == "closed"`, not merged, the issue's `closed_by.login == actor`,
    `head.sha == head_sha`.

Effect, in one transaction: store `external_settlement` = evidence plus GitHub's
facts (`merged`, `merged_by` or `closed_by`, `merge_commit_sha`, `closed_at`); advance
to `superseded`; delete the ownership row; queue one comment
`SETTLED OUTSIDE CONTRACT MASTER` with that record (key `<task>:external`). It never
queues a status and never calls `complete`.

Docs: the coordinator prompt names the command for a task blocked "Issue is closed"
whose work landed or was dropped outside the manager; `orca.md` gets a recovery
paragraph. Claude runs it under a coordinator lease, never automatically.

After merge, settle:

| Task | Issue | PR | State | Actor | Head |
|---|---|---|---|---|---|
| `task-d762104c253551e4ebb918a1` | D3S-166 | pve-orchenv#12 | merged | d3adc3II | `e51e1dd…` |
| `task-13266b8c79788c54d6c9e414` | D3S-169 | pve-orchenv#15 | merged | d3hl-codex | `a02bedd…` |

## Left to the builder

Names of private helpers, the test layout, and the exact comment text beyond its
first line.

---

# Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `settle-external` moves an active task whose issue is closed to `superseded`, after GitHub confirms Claude's evidence about the PR that was merged or closed outside the manager.

**Architecture:** one read-only reader method (`GitHub.pull_facts`), one manager method (`Manager.settle_external`) gated by a new phase operation, one CLI command under the turn lease. No phase, intake or schema change.

**Tech Stack:** Python 3.9+ stdlib, `unittest`, `gh api` for reads.

**Spec:** the design above (same file).

## Global Constraints

- Evidence keys exactly: `task_id`, `pr_url`, `state`, `actor`, `head_sha`, `reason`; all non-empty strings; `state` in (`merged`, `closed`); `head_sha` matches `[0-9a-f]{40}`.
- Allowed phases for operation `settle_external`: planning, ready, verifying, rework, awaiting_review (never implementing).
- Precondition: `task["blocked"] == "Issue is closed"`.
- Effect: phase `superseded`, record `external_settlement`, ownership row deleted, exactly one outbox comment with key `<task_id>:external` whose body starts `SETTLED OUTSIDE CONTRACT MASTER`; never a status entry.
- Any refusal raises `ContractError` and writes nothing.
- Run `python3 -m unittest discover -s tests -v` before each commit.

## Review Focus

1. A refusal after the GitHub read (for example the lease lost meanwhile) must still write nothing: the write transaction re-checks ownership, phase and `blocked`.
2. `merged_by` or `closed_by` null on GitHub (deleted user) must refuse cleanly, not crash: compare with `(x or {}).get("login")`.
3. A `pr_url` with a trailing slash, `.git` repo URL or a different owner's PR must refuse; reuse the repo/PR regex of `GitHub.confirm`.
4. Running the command twice: the second call refuses (stale token after the ownership row is gone) and queues nothing new.
5. Evidence whose `state` contradicts GitHub (`closed` for a merged PR, `merged` for one closed unmerged) must refuse.

---

### Task 1: Read-only PR facts

**Files:**
- Modify: `contract_master/github.py` (new method on `GitHub`)
- Modify: `tests/support.py` (`FakeReader.pull_facts`)
- Test: `tests/test_settle_external.py` (new, class `PullFactsTests`)

**Interfaces:**
- Produces: `GitHub.pull_facts(repository_url: str, number: int) -> dict` with keys `state` (`"open"`/`"closed"`), `merged` (bool), `merged_by` (login or None), `closed_by` (login or None), `head_sha`, `merge_commit_sha` (or None), `closed_at` (or None). Reads `repos/<o>/<r>/pulls/<n>`; reads `repos/<o>/<r>/issues/<n>` for `closed_by` only when the PR is closed. Uses `_repo(url)`.
- Produces: `FakeReader.pull_facts(repo, number)` built from `app.pulls[number]` (`closed_by` from an optional `closed_by` key on the fake pull, else None).

- [ ] **Step 1: Write the failing tests** with `GitHub.api` patched (`unittest.mock.patch.object(GitHub, "api", side_effect=paths.__getitem__)`):
  - `test_merged_pull_facts`: pulls payload merged by `{"login": "d3adc3II"}`, head `B`, merge commit `C` → facts `merged=True, merged_by="d3adc3II", head_sha=B, merge_commit_sha=C, state="closed"`; issues endpoint `{"closed_by": {"login": "d3adc3II"}}` → `closed_by="d3adc3II"`.
  - `test_closed_unmerged_pull_reads_closed_by`: `merged=False`, `merged_by=None` → `merged_by is None`, `closed_by` from the issues payload.
  - `test_open_pull_skips_issue_read`: state open → `closed_by is None` and the issues path never requested.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_settle_external -v`. Expected: FAIL, `AttributeError: ... 'pull_facts'`.
- [ ] **Step 3:** Implement `GitHub.pull_facts` and `FakeReader.pull_facts`.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Full suite, then commit `Read-only PR facts for settle-external (D3S-179)`.

### Task 2: `Manager.settle_external`

**Files:**
- Modify: `contract_master/phases.py` (`OPERATIONS["settle_external"]`)
- Modify: `contract_master/manager.py` (new method after `supersede`)
- Modify: `tests/test_phase_gates.py` (`ALLOWED` and `operations()`)
- Test: `tests/test_settle_external.py` (class `SettleExternalTests(WorkflowFixture)`)

**Interfaces:**
- Consumes: `reader.pull_facts(repo_url, number)` from Task 1.
- Produces: `Manager.settle_external(task_id, token, evidence, reader) -> dict` returning the stored `external_settlement` record (evidence plus `github` facts).

Order inside the method: validate the evidence shape; read transaction: `_owned(db, task_id, token, "settle_external", allow_blocked=True)` (the phase gate comes first), then `blocked`, task id, PR URL checks; GitHub read outside any transaction; write transaction: `_owned` again, `blocked` again, then record, `phases.advance(task, "superseded")`, `Store.save`, delete ownership, `queue_comment`.

GitHub agreement:
- merged: `facts["merged"]` and `facts["merged_by"] == actor` and `facts["head_sha"] == head_sha`;
- closed: `facts["state"] == "closed"` and not `facts["merged"]` and `facts["closed_by"] == actor` and `facts["head_sha"] == head_sha`.

Fixture helpers in the test file: `close_issue()` = `self.manager.intake(dict(self.issue, status="done", updated_at="2026-10-26T00:00:00.000Z"))`; `awaiting()` = start, implement, `open_pr(FakeApp)`, `verify` (as `CodexMergeTests.ready`), then a human merge `app.pulls[1].update(merged=True, state="closed", merged_by={"login": "person", "type": "User"}, merge_commit_sha=C)`; `evidence(**overrides)` with defaults `task_id=self.task_id, pr_url="https://github.com/example/repo/pull/1", state="merged", actor="person", head_sha=B, reason="Merged by hand after the 405 race"`.

- [ ] **Step 1: Write the failing tests:**
  - `test_settles_task_whose_pr_a_person_merged`: phase `superseded`; `active` column 0; no ownership row; `external_settlement["github"]["merge_commit_sha"] == C`; outbox has one row with key `<task>:external`, payload kind `comment`, body starts `SETTLED OUTSIDE CONTRACT MASTER`; no outbox row with kind `status`.
  - `test_settled_task_cannot_reach_done`: after settling, `complete(task_id, token, self.completion(confirm=False))` raises `ContractError`; phase still `superseded`; no `Done` status queued.
  - `test_settles_planning_task_on_another_pr`: planning task (only `start()`), no own PR; a separate PR in `FakeApp.pulls` merged by `d3hl-codex` → settles.
  - `test_reconcile_after_settling_reports_accounted_for`: a later `intake` of the closed issue returns reason `Revision already accounted for` and `queued` False.
  - `test_closed_pr_settles_with_closer`: PR closed, not merged, fake `closed_by="person"`, evidence `state="closed"` → settles.
  - `test_refusals_write_nothing` (one `subTest` each, asserting `ContractError`, phase unchanged, outbox row count unchanged): issue still open; evidence `task_id` of another task; missing key; extra key; `state="abandoned"`; short `head_sha`; PR of `https://github.com/other/repo/pull/1`; `pr_url` with a trailing slash; PR number 2 while the task recorded PR 1; GitHub actor differs; GitHub head differs; `state="merged"` for an unmerged closed PR; `state="closed"` for a merged PR; PR still open; `merged_by` null.
  - `test_refuses_while_implementing`: after `prepare_dispatch` and closing the issue → `ContractError` containing `Invalid phase`.
  - `test_refusal_after_the_read_writes_nothing`: a reader whose `pull_facts` deletes the ownership row before returning (a takeover during the read) → `ContractError`; phase unchanged; outbox count unchanged.
  - `test_second_run_refuses`: settle, then the same call raises `ContractError` (stale token); outbox count unchanged.
  - `test_requires_turn_lease`: `Manager(self.database, self.registry)` without lease → `ContractError`; phase unchanged.
  - In `tests/test_phase_gates.py`: add `"settle_external": {"planning", "ready", "verifying", "rework", "awaiting_review"}` to `ALLOWED` and `"settle_external": lambda: m.settle_external(tid, tok, <evidence with task_id=tid>, FakeReader(FakeApp()))` to `operations()`.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_settle_external tests.test_phase_gates -v`. Expected: FAIL, `AttributeError: ... 'settle_external'` and the policy table mismatch.
- [ ] **Step 3:** Implement `phases.OPERATIONS["settle_external"]` and `Manager.settle_external`.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Full suite, then commit `settle-external: settle a task whose PR was merged or closed by hand (D3S-179)`.

### Task 3: CLI command and runbook

**Files:**
- Modify: `contract_master/__main__.py` (`COMMANDS`, `LEASE_COMMANDS`, `run`)
- Modify: `docs/operations/coordinator-prompt.md` (after the `codex-merge` paragraph), `docs/operations/orca.md` ("Interruption and unknown outcomes")
- Test: `tests/test_settle_external.py` (class `CliTests(WorkflowFixture)`), `tests/test_docs.py`

**Interfaces:**
- Consumes: `Manager.settle_external` from Task 2.
- Produces: `python3 -m contract_master settle-external TASK TOKEN FILE --lease LEASE`, calling `manager.settle_external(args.task, args.token, read(args.file), github.GitHub())`.

- [ ] **Step 1: Write the failing tests:**
  - `test_cli_requires_lease`: `parser().parse_args([... "settle-external", tid, tok, file])` without `--lease` raises `SystemExit`; `"settle-external" in LEASE_COMMANDS`.
  - `test_cli_settles_with_reader`: patch `contract_master.github.GitHub.pull_facts` to return merged facts for the fixture → `run(args)["github"]["merged_by"] == "person"` and phase `superseded`.
  - `test_runbook_names_settle_external` in `tests/test_docs.py`: both docs contain `settle-external` and `Issue is closed`.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_settle_external tests.test_docs -v`. Expected: FAIL.
- [ ] **Step 3:** Wire the command; write the docs. Prompt text: a task blocked "Issue is closed" whose PR a person merged or closed (or whose work landed in another PR) is settled with `settle-external`, Claude's evidence checked against GitHub; it ends `superseded`, never Done, and is run only when Claude has read the PR. `orca.md`: the same as a recovery paragraph.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Full suite, then commit `settle-external CLI and runbook (D3S-179)`.

### After the PR merges (coordinator turn, not part of the branch)

Under a lease from the clean `main` checkout, write the two evidence files to the temp directory and run `settle-external` for D3S-166 (pve-orchenv#12, merged, `d3adc3II`, `e51e1dd…` full SHA from GitHub) and D3S-169 (pve-orchenv#15, merged, `d3hl-codex`, `a02bedd…`); `flush` the outbox; confirm the next `reconcile` no longer lists them as blocked.
