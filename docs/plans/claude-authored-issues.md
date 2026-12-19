# Claude-authored Linear issues

Manual manager change (see [skills policy](../policies/skills.md#manual-manager-changes)).

## Design

### Intent

The owner no longer writes Linear issues by hand. A request starts as a chat with
Claude; Claude writes the complete issue in Linear. The owner keeps one decision:
a single click that approves the issue before any work starts. Without that click
nothing is queued and no worker runs.

### Goals

- In a chat session with a person, Claude may create and edit Linear issues
  directly with the Linear tools: title, readable description, the
  `contract-master` machine block from the [issue template](../templates/issue.md),
  the repository label, parent/child structure and dependency relations.
- Every issue Claude creates carries the label `needs-approval`.
- Intake treats an issue carrying `needs-approval` as not approved: no task is
  queued, no `TRIAGE:` missing-information comment is posted, and the outcome
  reason says it is awaiting approval.
- Approval is removing the label. The next coordinator reconciliation triages the
  issue exactly as it does today.

### Non-goals

- Authenticating who removed the label. Anyone with Linear access who removes it
  approves the issue.
- Changing human-written issues: without the label they behave as today.
- Changing workflow writes. Plans, comments, status, Done and HANDOFF still go
  only through the manager outbox.
- A new outbox "create issue" operation (approach B, rejected).

### Anti-goals

- Claude removing `needs-approval` itself, or creating an issue without it. That
  would let unread work start, which is the one thing this change must prevent.
- Claude writing Linear directly during a coordinator turn.

### Constraints

- Direct Linear writes are allowed only in a chat session with a person present,
  never while a coordinator turn holds the turn lease.
- Before creating an issue Claude checks for an existing match (`list_issues`) to
  avoid duplicates, and shows the person the issue link.
- Claude never invents scope: anything the person did not settle in the chat is
  asked in the chat, not guessed into the machine block.
- Labels and comments do not create a task revision (`manager.py`), so removing the
  label approves the same revision Claude wrote.

### Approaches

- **A. Claude creates the issue directly, held by a label (chosen).** Small intake
  change plus policy text; the issue appears while the person is still in the
  chat. Narrow exception to "the outbox is the only Linear writer", limited to
  chat sessions.
- **B. Claude queues issue creation through the outbox.** Keeps the outbox the sole
  writer, but needs a new operation, marker-based reconciliation in descriptions
  and a schema change, and the issue only appears after `flush-one`. Rejected:
  more code for the same safety.
- **Approval by Linear status** (e.g. Backlog → Todo). Rejected: statuses differ
  per team and the policy preserves existing project states.

### Decided by the owner

- Requests start in a chat with Claude.
- One-click approval before work starts.
- Approach A.

### Claude's calls (owner may override)

- Label name `needs-approval`, a constant beside `LABEL_PREFIX` in `manager.py`,
  not a registry field. Claude creates the label in the team if it is missing.
- An issue that gets `needs-approval` added back before dispatch takes the same
  path as an incomplete issue (invalidated, unqueued) but without a comment.
- The coordinator guard (`contract_master/guard.py`) also refuses Linear MCP write
  tools while the turn lease is held, so the coordinator-turn rule is enforced, not
  only written.

### Files the change touches

- `contract_master/manager.py`, `contract_master/adapters.py`: approval label check
  in intake.
- `contract_master/guard.py`: refuse Linear write tools during a turn, and Bash
  `orca linear` write subcommands (`save-issue`, `status set`, `label …`, etc.).
  The outbox's own `flush-one` is unaffected: it calls Orca from Python, not from
  a Bash `orca linear` command.
- `.claude/settings.json`: extend the PreToolUse matcher to the Linear MCP tools
  (today it only matches Edit/Write/Bash/Agent).
- Tests: `tests/test_adapters.py` (or `test_workflow.py`), `tests/test_guard.py`.
- Policy text: `AGENTS.md`, `docs/policies/workflow.md` (Owners table, Intake),
  `docs/policies/superpowers.md` (Linear write rule), `docs/policies/context-and-security.md`,
  `docs/operations/coordinator-prompt.md`, `docs/templates/issue.md`.

### Left to the builder

- Exact outcome wording and where the label check sits in `_triage`.
- How the guard identifies Linear write tools (tool-name match on the
  `mcp__*Linear__save_*`, `delete_*`, etc. families).

---

# Implementation plan

**Goal:** Claude writes Linear issues in chat sessions, held by `needs-approval`
until a person removes the label; coordinator turns cannot write Linear directly.

**Architecture:** One label check at the top of `Intake._triage` holds unapproved
issues without a comment. The coordinator guard gains a Linear-write rule for MCP
tools and `orca linear` commands, gated by the existing turn lease. Policy text
records the chat-session exception.

**Tech stack:** Python 3 stdlib, `unittest`.

**Spec:** the Design section above.

## Global constraints

- Label name exactly `needs-approval`; match it case-insensitively.
- Held issues: no task, no outbox entry, outcome `{"queued": False, "issue": <identifier>, "reason": "Awaiting approval: remove the needs-approval label"}`.
- The guard acts only during a turn lease; outside a turn every call passes (unchanged).
- Linear MCP reads (`get_*`, `list_*`, `search_*`, `extract_*`) pass during a turn; every other Linear MCP tool is blocked (fail closed).
- `orca linear` read subcommands `issue`, `list-issues`, `list`, `search`, `team`, `project` pass; every other `orca linear` subcommand is blocked.
- Run `python3 -m unittest discover -s tests -v`; all tests pass, including `test_style.py`.

## Review focus

1. Label spelled `Needs-Approval` by a person in Linear → still held (Task 1 test).
2. Label added back after the task was queued → active task gets `blocked` and `needs_replan` (Task 1 test).
3. Issue with no `labels` key → label check must not crash; normal "labels missing" triage path runs (Task 1 test).
4. `orca-ide`/`/usr/bin/orca` program names and `echo orca linear save-issue` → blocked / allowed respectively (Task 2 test).
5. Linear read tools during a turn keep working, so the coordinator can still read issues (Task 2 test).

---

### Task 1: Hold `needs-approval` issues in intake

**Files:**
- Modify: `contract_master/manager.py` (constant beside `LABEL_PREFIX`, line 16)
- Modify: `contract_master/adapters.py` (`Intake._triage`, lines 153-183)
- Test: `tests/test_adapters.py` (`AdapterTests`)

**Interfaces:**
- Produces: `manager.APPROVAL_LABEL = "needs-approval"`; `adapters.awaiting_approval(issue: dict) -> bool` (True when any `issue.get("labels") or []` name, lower-cased, equals `APPROVAL_LABEL`).

- [ ] **Step 1: Write the failing tests** in `AdapterTests`, using `self.full()` and the `Source` stub pattern of `test_missing_block_and_parent_remain_unqueued`:
  - `test_needs_approval_holds_issue_without_comment`: labels include `{"id": "l2", "name": "Needs-Approval"}` → `result[0]["queued"]` is False, `result[0]["reason"] == "Awaiting approval: remove the needs-approval label"`, `self.outbox_count()` unchanged. Then drop the label and reconcile again → `result[0].get("reason")` is not the awaiting-approval reason (intake proceeds as for any unlabelled issue).
  - `test_needs_approval_added_back_blocks_queued_task`: `self.start()`, then reconcile with the label → `self.manager.task(self.task_id)` has `needs_replan` True and `blocked` equal to the reason.
  - `test_missing_labels_still_reach_normal_triage`: delete `full["issue"]["labels"]` → reason contains `"Issue labels missing"`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_adapters -v` → the two needs-approval tests FAIL.
- [ ] **Step 3: Implement.** Add `APPROVAL_LABEL` and `awaiting_approval`. In `_triage`, right after `self.manager.dependency(...)` and before the `try`, if `awaiting_approval(full["issue"])`: call `self.manager.invalidate_issue(summary["id"], reason)` and return the held outcome. No outbox entry.
- [ ] **Step 4: Run** `python3 -m unittest tests.test_adapters -v` → PASS.
- [ ] **Step 5: Commit** `git commit -m "Hold needs-approval Linear issues in intake"`.

### Task 2: Guard refuses Linear writes during a coordinator turn

**Files:**
- Modify: `contract_master/guard.py` (`check`, `_check_words`, module docstring)
- Modify: `.claude/settings.json` (PreToolUse matcher)
- Test: `tests/test_guard.py`

**Interfaces:**
- Produces: `guard.LINEAR_MCP_MATCHER = "mcp__.*[Ll]inear.*"` (appended to the settings matcher); `guard.LINEAR_READ_TOOLS = ("get_", "list_", "search_", "extract_")`; `guard.LINEAR_READ_COMMANDS = {"issue", "list-issues", "list", "search", "team", "project"}`.

- [ ] **Step 1: Write the failing tests:**
  - `test_linear_mcp_writes_are_blocked`: `{"tool_name": "mcp__claude_ai_Linear__save_issue"}`, `..._save_comment`, `..._delete_comment` → not None; `..._get_issue`, `..._list_comments`, `..._search_documentation` → None.
  - `test_orca_linear_writes_are_blocked`: `orca linear save-issue --title x`, `orca-ide linear label remove T-1 x`, `/usr/bin/orca linear status set T-1 --to Done`, `cd x && orca linear relation add a b` → not None; `orca linear issue T-1`, `orca linear list-issues`, `orca linear team labels`, `echo orca linear save-issue`, `python3 -m contract_master flush-one` → None.
  - Update `test_shared_settings_load_the_guard`: expected matcher set becomes `guard.EDIT_TOOLS | guard.AGENT_TOOLS | {"Bash", guard.LINEAR_MCP_MATCHER}`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_guard -v` → the new tests FAIL.
- [ ] **Step 3: Implement.** In `check`: a tool whose name matches `re.match(r"mcp__.*linear__", tool, re.I)` is blocked unless its suffix after the last `__` starts with one of `LINEAR_READ_TOOLS`. In `_check_words`: when `_program(words)` starts with `"orca"` and `_after(words, program)[0] == "linear"`, block unless the next word is in `LINEAR_READ_COMMANDS` (no next word = help, passes). Reason text: `"Blocked a Linear write: coordinator turns write Linear only through the manager outbox (flush-one)."` Append `|mcp__.*[Ll]inear.*` to the settings matcher. Add one docstring line.
- [ ] **Step 4: Run** `python3 -m unittest tests.test_guard -v` → PASS.
- [ ] **Step 5: Commit** `git commit -m "Guard blocks direct Linear writes during coordinator turns"`.

### Task 3: Policy text

**Files:** `AGENTS.md` (line 17), `docs/policies/workflow.md` (Owners table Claude row; Intake paragraph), `docs/policies/superpowers.md` (lines 21-23; add an "Issue authoring" row/section), `docs/policies/context-and-security.md` (line 58), `docs/operations/coordinator-prompt.md` (line 69), `docs/templates/issue.md`.

- [ ] **Step 1: Edit text.** Exact rules to state:
  - Claude may create and edit Linear issues directly only in a chat session with a person, never during a coordinator turn (guard-enforced).
  - Every issue Claude creates carries `needs-approval`; Claude never removes it. Removing it is the person's approval; intake holds labelled issues silently.
  - Claude checks for an existing matching issue first, fills the machine block only with what the person settled in the chat, and gives the person the issue link.
  - All workflow writes (plans, comments, status, Done, HANDOFF) still go only through the manager outbox; `AGENTS.md` keeps "the manager is the only Linear *workflow* writer".
- [ ] **Step 2: Run** `python3 -m unittest discover -s tests -v` → all PASS.
- [ ] **Step 3: Commit** `git commit -m "Policy: Claude authors Linear issues behind needs-approval"`, then push the branch and open a PR (Codex review or human merge).
