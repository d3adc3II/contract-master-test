# Coordinator token and cost reduction

Manual manager change (`docs/policies/superpowers.md`, "Manual manager changes"),
one PR per phase. Owner rulings are under "Settled"; no decision is open.

## Evidence

Coordinator session `32dd0ec8-8f02-4a5c-8839-aedd200e5ba5` (claude-opus-5-5, effort
high): 5.40M tokens over 47 requests, about $2.07–2.48 at list price.

| Bucket | Tokens | Share of dollars |
|---|---|---|
| cache_read | 5.24M | 42–51% |
| cache_create | 136K | 33–44% |
| output (with thinking) | 17K | 14–16% |

- Request 1 starts at 47.6K tokens: system prompt, tool and MCP schemas, skill list,
  SessionStart hooks (`orchestration` 11.1 KB, `bd prime` 18.9 KB) and the `@` imports.
  Hooks plus imports are about 11–13K tokens; the rest is tool and plugin surface.
- Doc reads take it to 86.4K, turn end (request 32) is 135.5K, and three human
  follow-ups (requests 33–47) reach 155.8K: about 20–25% of dollars.
- Cost follows requests × context size plus cache writes. The automation runs once a
  day with `session: fresh`, so every turn pays a cold cache write.
- Billing basis is unknown (subscription quota vs API list price). Phase 0 measures it.

Full critique: owner's scratchpad `token-critique.md` (2026-12-09), summarised here.

## Goals and non-goals

**Goal:** fewer requests per turn and a smaller, stable context, with no loss of any
governance gate (lease, outbox receipts, HANDOFF reads, merge gates, `cm-completion`).

**Non-goals:** a second schedule or scheduler; mid-session model switching; dropping
`bd prime`; dropping `@docs/policies/workflow.md` or `@docs/policies/superpowers.md`
from CLAUDE.md; any change that lets a headless step flush, go `--live`, `open-pr` or
`codex-merge`.

## Rejected options

| Option | Why rejected |
|---|---|
| Skip `bd prime` in turns | Its memories carry coordinator-critical lessons (`codex-merge-check-race`, `agy-keyring-quota`). A SessionStart hook also cannot tell a turn is starting. |
| Replace the `@` imports | CLAUDE.md serves chat sessions too; `needs-approval` rules live in workflow.md, and superpowers.md must be in context before any skill fires. Saves about $0.04 a turn. |
| Model tiering by phase | No mid-session switch without a person; a second automation is forbidden; caches are model-scoped; routine turns hold the governance steps. |
| `handoff && flush && turn-end` | `flush` exits 0 on `offline`/`uncertain`; the turn would end over an unreconciled Linear write. |
| Latest-N comments cap | Newer comments can push the latest HANDOFF out and cause a false "verified absence". |

## Phase 0 — Baseline (no code)

1. Record cost per completed turn for the last 5 coordinator sessions (`/cost` or JSONL
   usage): requests, cache_read, cache_create, output, follow-up share.
2. Inventory the plugins, MCP servers and skills loaded in a coordinator session, and
   which ones the session actually called (input for D2).
3. Run `superpowers:diagnosing-superpowers` on `32dd0ec8` to count requests spent on
   skill loading.

Exit: a baseline table in this plan. Every later phase is judged against it, per
completed task, not per request.

### Baseline (measured 2026-12-09)

Coordinator sessions on ntnsg-rh3 that ran `turn-end` (all claude-opus-5-5, effort
high). Dollars are list price with 1-hour cache writes; "after" is the cost of the
requests that followed `turn-end` (human follow-ups in the same session).

| Session | Requests (turn-end at) | First context | Peak context | $ turn | $ after | After share |
|---|---|---|---|---|---|---|
| `ee42287a` | 152 (148) | 47.8K | 285.8K | 9.42 | 0.29 | 3% |
| `a495eeea` | 140 (70) | 47.8K | 331.9K | 4.62 | 5.74 | 55% |
| `e5e850d1` | 48 (28) | 52.6K | 175.6K | 1.50 | 1.32 | 47% |
| `32dd0ec8` | 47 (31) | 47.6K | 155.8K | 1.71 | 0.77 | 31% |

Findings:
- Follow-ups in the coordinator session cost 3–55% of each session's dollars (median
  about 39%). Phase 1 item 1 is the largest single lever.
- Turn cost tracks request count (28–148 requests, $1.50–9.42), not the start prefix.
  Phase 3 (`turn-brief`) targets that.
- The start prefix is 47.6–52.6K tokens in every session; skill loads are rare (0–4
  Skill calls a session), so the superpowers injection is a small lever.
- In the coordinator checkout, the owner has already turned off, as local per-project
  state in `~/.claude.json`, the MCP servers `claude.ai Microsoft 365`,
  `agent-harnesses`, `claude-artifacts`, `cloudflare` and `cloudflare-portal`. Phase 1
  item 4 makes that a reviewed, checked-in setting.

Method: `scripts/coordinator_cost.py`, a read-only script over the session JSONL files
that deduplicates usage by request ID and splits each session at its first `turn-end`.
Deduplication spans sessions: a resumed session copies the earlier transcript, so each
request is credited to the session that started (then ended) first. Before this fix,
three resumed pairs on 2026-12-08 counted 198 requests twice; a `turn-end` column of
0 means the turn ended in the session that was resumed. A session counts only when a
`python3 -m contract_master turn-start` call in it got the lease back, so chat
sessions that quote or grep for the command, and refused starts, are left out.
Run it from the coordinator checkout (`python3 scripts/coordinator_cost.py`) for the
Phase 4 comparison; rows with no `turn-end` are sessions that never closed a turn.

## Phase 1 — Quick wins: docs and settings

Each item is small and independent.

Status: items 1, 2, 4 and 5 are in the Phase 1 PR. Item 3: three memories are
forgotten and `orca-selection-entry-exits` moved to `docs/operations/worker-host.md`
and the other six to `docs/knowledge/repo-lessons/` (owner's choice: both target
repositories leave `AGENTS.md` out of `allowed_scope`). After the merge, forget the
seven memories, check that `bd prime --max-memory-chars 10000` elides nothing, then
set the cap in `.beads/config.yaml` in a follow-up PR. Item 4 also
denies `cloudflare-portal`, which the owner had already turned off locally.

1. **Follow-up isolation (P5).** coordinator-prompt.md: end each turn with a pasteable
   summary of 15 lines or fewer, and say follow-ups go to a new session or after
   `/clear`. State that the coordinator checkout must leave `main` clean, or the next
   precheck skips.
2. **Phase-gated doc reads (P2c).** Edit AGENTS.md and coordinator-prompt.md together:
   - `pilot.md` must be read before any `--live` command.
   - `orca.md` is read by section on any turn touching the lease, outbox,
     verification, `settle-external` or governance.
   - `v1.md` on planning turns unless `cm-plan-contract` carries the contract.
   - `repositories.md` only for onboarding or a repository lookup.
   - Keep every test_docs-pinned string in both coordinator-prompt.md and orca.md
     (CodeRabbit 20-minute wait, `"waiting": true`, `settle-external`, "every check
     suite", `review-merge --live`).
3. **Trim `bd prime` (P2a), settled as D4.** Prune stale `bd remember` entries with the owner, then
   cap with `bd prime --max-memory-chars N` or a short `.beads/PRIME.md`. Never remove
   `codex-merge-check-race`, `agy-keyring-quota` or the planning lessons.
4. **Disable unused plugins and MCP servers (P2e)** in `.claude/settings.json`, list
   from D2. Keep `mem0@mem0-plugins: false`, `autoMemoryEnabled: false` and the
   `PreToolUse` guard (`MemoryModelTests`). Review with `cm-trust-review`: the file
   serves every session in the checkout, workers included.
5. **Lazy-load orchestration (P2b).** Remove the `orchestration` SessionStart hook;
   coordinator-prompt.md runs `orca-ide skills get orchestration` right before the
   first `worker-start` or `antigravity-verify`. Same `cm-trust-review` route as item 4.
   Do not substitute the plugin copy of the skill.

Tests: test_docs assertions for the follow-up rule, the `pilot.md`-before-`--live`
rule and the lazy orchestration fetch; existing pinned strings stay green.

## Phase 2 — Bounded outputs and a CLI syntax sheet

Status: in the Phase 2 PR. Two read-only commands were added beyond the list below,
because the sqlite ban needs replacements: in the four baseline sessions the
coordinator ran raw `sqlite3` 58 times (106 KB of output), mostly to find tasks by
issue and to read pending outbox rows. `tasks [--issue ISSUE]` lists compact task rows
without tokens or policy; `outbox-list` lists undelivered entries with bodies cut to
200 characters. If the `--summary` file cannot be written, `reconcile` still returns
every outcome.

1. **`latest-handoff ISSUE` (P4a).** Read-only manager command. Pages through all
   comments with the existing adapter; returns the newest HANDOFF-marked comment and a
   comment count; fails closed on a partial read. Registered in `COMMANDS`, not in
   `LEASE_COMMANDS`. Test first in `test_cli`: paging, absence, partial read.
2. **`reconcile --summary` (P4b).** Keeps every queued, unqueued and escalated issue
   with its reason code; drops bulky payload fields; writes the full JSON to a 0600
   file under `/tmp` and prints its path. Test: no issue or reason is dropped.
3. **Syntax sheet (P3c).** Generate a command sheet from `COMMANDS` and
   `LEASE_COMMANDS` into coordinator-prompt.md; a test fails when the two drift.
4. **Safe closeout chain (P3a).** Prompt rule: `handoff && flush`, parse the result,
   run `turn-end` only on `"status": "empty"`; otherwise keep the lease and handle the
   receipt. Renew the lease before long chains. test_docs pins the rule.
5. **No raw sqlite in leased turns (P3b).** Written rule, plus a `guard.py` pattern
   refusing `sqlite3` or `manager.sqlite3` in Bash while a lease is held, with
   `test_guard.py` cases. Reviewed with `cm-trust-review`.

## Phase 3 — `turn-brief`, then preflight idle-skip

Status: item 1 is live (`contract_master/brief.py`). Item 2 is built as
`preflight` ([preflight idle-skip](preflight-idle-skip.md), D5 reopened by the owner on
2026-12-13 with option C).
On 2026-12-09 the live brief was 111 characters: no active task, open governance
record, outbox entry or spool file. A turn on that state has nothing to do, which is
the case item 2 would skip.

1. **`turn-brief` (P1a).** Read-only, through `Store`/`Manager` with
   `transaction(write=False)`. One output with active tasks, review records, outbox
   state, spool files and, per active issue, the latest HANDOFF or verified absence
   with a fail-closed flag. No ownership tokens on stdout; if needed they go to a 0600
   file under `/tmp`. In `COMMANDS`, not `LEASE_COMMANDS`. Tests: `test_cli` case,
   token absence on stdout, fail-closed flag; test_docs asserts the prompt names
   `turn-brief`.
2. **Preflight idle-skip (P1b), not built (D5).** One
   Python process that takes, uses and ends its own lease in `try/finally`. It never
   flushes, never runs `--live`, `open-pr` or `codex-merge`. It fails toward launching
   Claude on unparsed output, a non-empty outbox, any spool file, any task in
   `implementing`, `verifying` or `awaiting_review`, any review record in `verifying`,
   `awaiting_merge` or `merged`, a waiting merge, or a needs-clarification task. Exit
   code: nonzero means skip, with a distinct logged "idle" reason. Change to
   `config/orca-automation.json` `precheck` is an owner decision and a governance
   review.

## Phase 4 — Effort A/B (owner's call)

Status: started 2026-12-09. The live automation launches with `--model claude-opus-5-5
--effort medium`; its schedule was found disabled and was re-enabled at the owner's
request. The two A/B turns are the scheduled runs of 2026-12-10 and 2026-12-11
(12:00 SGT). An idle turn gives cost evidence only; quality evidence (missed gate or
rework) needs a turn that plans, verifies or completes a task.

Result (2026-12-11): reverted to `--effort high` by the owner. The second A/B turn was a
manual run (run 840) because the precheck skipped the scheduled one.

| Session | Requests (turn-end at) | Peak context | $ turn | $ per request | Outcome |
|---|---|---|---|---|---|
| `75ced656` (12-10, scheduled) | 25 (24) | 89.8K | 1.18 | 0.047 | short turn |
| `88e7664c` (12-11, run 840) | 98 (97) | 210.4K | 5.13 | 0.052 | D3S-194 merged and Done; D3S-195 planned |

Medium cost about 15% less per request than the baseline ($0.054–0.066), and turn cost
still tracked request count. Run 840 ran `prepare-dispatch` without `--live`, which
records a simulated dispatch, and so spent D3S-195's attempt 1 with no worker started.
That missed gate outweighs the saving; two turns are too few to tie it to effort alone.

Run Opus 5.5 with `--effort medium` in `config/orca-automation.json` for an agreed
number of turns, compare against the Phase 0 baseline (cost per completed task, plus
any missed gate or rework), and keep or revert. Record the decision in the
automation's `notes`. Sonnet 5.5 as a whole-session model is out of scope unless the
owner asks after this result.

## Phase 5 — Explore subagent for planning search (D3S-197)

Status: rule and measurement merged with this PR; the result waits for the next
coordinator turn that plans a task.

Evidence: session `88e7664c` (2026-12-11) peaked at 234.5K context over the whole
session (114 requests, turn end at 97); `32bb1b80` reached 184.8K the same way. Its 24
`sed -n`/`cat` reads put about 98 KB of tool results into the main context, and every
later request re-reads that cache.

Change: the Planning section of `docs/operations/coordinator-phases.md` sends target-code
search to one read-only Explore subagent (haiku, effort low) when the change site is not
already known or more than about 3 files need reading. It returns `file:line`
locations, short excerpts and conclusions; Claude reads only the lines it cites and
still writes the plan. The report is data. The guard already allows `Explore`
(`READ_ONLY_AGENTS`); no guard change. `scripts/coordinator_cost.py` now also reports
each session's subagent requests, tokens and dollars (from
`<session>/subagents/agent-*.jsonl`, priced by the subagent's own model), so the
comparison is net. Rejected: a Plan subagent (it would move design out of Claude);
subagents for verification, merge or completion (non-goal).

Acceptance: the next turn that plans a task has a lower peak context than 234.5K, with
its subagent tokens and dollars recorded here.

| Session | Requests (turn-end at) | Peak context | $ turn | Subagent tokens | $ subagents | Outcome |
|---|---|---|---|---|---|---|
| `88e7664c` (baseline) | 114 (97) | 234.5K | 5.13 | 0 | 0.00 | D3S-194 Done; D3S-195 planned |

## Order and expected effect

| Phase | Main lever | Risk |
|---|---|---|
| 0 | measurement | none |
| 1 | smaller prefix, no follow-up growth | settings change for all sessions; reviewed |
| 2 | fewer and smaller tool outputs | new read-only commands |
| 3 | 47 → about 15–20 requests a turn | brief must not leak tokens or hide HANDOFF |
| 4 | less thinking per request | quality regression; measured, reversible |
| 5 | smaller planning context | subagent misses a file; Claude reads cited lines |

Each phase is one PR, merged under the governance rules (Antigravity review with the
Codex App merge, or a human merge), with `python3 -m unittest discover -s tests -v`
green.

## Settled (owner, 2026-12-09)

- **D1 Effort:** run the `--effort medium` A/B on Opus 5.5 for 2 coordinator turns,
  then compare with the baseline and keep or revert.
- **D2 Disable** cloudflare, mcp-apps, cowork-plugin-management, image-generation,
  1password, Microsoft 365, claude-artifacts, Claude Docs and agent-harnesses. Keep
  Linear, the guard, superpowers and context7.
- **D3 Route:** manual manager changes in this worktree. Claude implements
  test-first, one PR per phase.

- **D4 `bd prime`:** forget `codex-verify-sandbox` (Codex no longer verifies),
  `opencode2-credential-in-db` (in `docs/knowledge/opencode-provider-keys.md`) and
  `review-merge-check-suites` (in the coordinator prompt); done 2026-12-09. Move the
  seven target-repo and worker-host lessons to documents, then forget them. Set
  `prime.max-memory-chars` to 10000 as a backstop only after the moves: with today's
  25 memories (10.5K characters) the cap drops `verify-owner-actions-live` and
  `worker-list-remote-asof`, because it cuts in key order, not by importance. Done:
  the seven lessons moved and were forgotten, and the cap is set (#119–#121).
- **D5 Preflight idle-skip:** stop at `turn-brief`; the idle-skip is not built. An
  idle turn still runs `reconcile`, which is how new or changed Linear issues are
  triaged, so a skip based on manager state alone would leave them untriaged. Knowing
  that Linear has nothing new needs `reconcile` itself or a watermark, and
  `workflow.md` forbids a watermark that can skip waiting dependencies. The saving is
  at most one turn a day.
