# Preflight idle-skip (D5)

Manual manager change (`docs/policies/superpowers.md`, "Manual manager changes").
Builds Phase 3 item 2 of the [coordinator token reduction](coordinator-token-reduction.md)
plan, which D5 had left unbuilt. The owner chose option C on 2026-12-13.

## Why

Audit of 2026-12-13 (session JSONL, list prices):

- Since 2026-12-12 there were 15 completed coordinator runs: 1 scheduled, 14 manual.
  The owner starts manual runs when something is urgent. Orca's `automations run`
  skips the precheck.
- At least 9 of the 12 turns checked were idle. Each cost $0.52–0.95 over 11–24
  requests. Idle turn `1582497c` showed the pattern: an empty brief, reconcile with
  nothing queued or retried, review-scan with no records and an empty outbox.
- D5 rejected a skip based on manager state alone: reconcile is how new and changed
  Linear issues are triaged, and review-scan is how governance PRs are found. This
  design keeps both. They run in Python, without Claude.

## Goals, non-goals, anti-goals

- **Goal:** an idle turn costs nothing when scheduled. A manual run stops after about
  2 requests (roughly $0.30–0.40, mostly the start prompt). Every run still
  reconciles Linear and scans governance PRs.
- **Non-goals:** treating a task blocked on a person as idle (such a turn still runs
  in full; a later change can narrow it); changing reconcile, review-scan or any gate;
  a watermark; a second schedule.
- **Anti-goals:** a skip that drops a triage comment, a queued task, a retry, an open
  governance record, a spool file or an outbox entry. The preflight flushing, going
  `--live`, opening a PR or merging. A crash or parse error that counts as idle.

## Approaches

| Option | Trade-off | Verdict |
|---|---|---|
| A. `wake` wrapper used instead of the Run button, plus the precheck | $0 for idle runs, but the Run button still bypasses it | rejected: urgent runs come from the button |
| B. `preflight` as the prompt's first step | covers every run, needs no habit change; idle costs the start prompt | part of C |
| **C. B plus the precheck** | B, and scheduled idle ticks never start Claude | **chosen (owner, 2026-12-13)** |

## Design

### `preflight [--hold]` (new manager command, `contract_master/preflight.py`)

Not in `LEASE_COMMANDS`, because it takes its own lease. In order:

1. `turn-start`. If refused, return `{"idle": false, "reason": "lease held"}` and
   exit 0. Inside a turn, this means stop and report, as now. The precheck has
   already run `turn-check`.
2. Inside `try`, with that lease, the same calls a turn makes: `turn-brief`,
   `reconcile --summary`, `review-refresh`, `review-gap`, `review-scan` (skipped if
   refresh refuses, which makes the result not idle), `review-list --summary`, then
   the brief's outbox and spool reads once more, after reconcile.
3. **Idle** only when all of these hold: the brief is `complete`, with no active
   tasks, reviews, spool files or local handoffs; reconcile has no `queued`, no
   `retry` and no `summary_failed`; refresh did not refuse; every gap row is
   `current`; review-scan and `review-list --summary` have no open rows; the outbox
   is empty after reconcile. Anything else is not idle, with the first failing rule
   as `reason`.
4. Output: `{"idle": bool, "reason": str, "lease": <id or null>, "brief": ...,
   "reconcile": <summary>, "reviews": <list summary>}`. No ownership tokens.
5. `finally`: end the lease, unless `--hold` was given and the result is not idle.
   In that case the lease is returned and the turn continues on it. An exception
   always ends the lease and propagates (non-zero exit), never idle.
6. Exit code **3** only for a confirmed idle result. Every other result, including a
   crash, uses another code, so a broken preflight launches Claude.

It never calls `flush`, `flush-one`, any `--live` path, `open-pr`, `codex-merge` or
`review-merge`.

### Precheck (`config/orca-automation.json`)

Append `&& { python3 -m contract_master preflight >/dev/null; test $? -ne 3; }` after
`turn-check`. Idle means skip. Because a skipped run is not `completed`, the next tick
(every 2 hours, 12:00–20:00 SGT) checks again for free. The live Orca automation is
updated with the same string after merge, only with the owner's go-ahead, and the
notes record it.

### Prompt (`docs/operations/coordinator-prompt.md`)

The first instruction, before any document read: run `doctor` and
`preflight --hold` in one command. If the result is idle, report one line and stop
without reading anything else. Otherwise keep the returned lease and work from the
returned brief, reconcile summary and review list. Do not rerun `turn-start`,
`turn-brief`, `reconcile` or the review commands this turn. The Lease and "Brief and
reconcile" sections then describe that hand-over. Everything after them is unchanged.

## Constraints

- Lease rules in `docs/operations/orca.md` still hold. The preflight must finish well
  inside the 60-minute lease (reconcile is the slow step; measure it).
- The precheck shell must reach Linear (Orca CLI) and GitHub (App token) the way a
  turn does. A failed read is a crash or a `retry`, so it launches Claude (safe, but
  saves nothing). Check this once on ntnsg-rh3 before changing the live precheck.
- If Orca times out or kills the precheck, the tick is skipped, not launched. Measure
  preflight's wall time on the host. If it comes close to any Orca precheck limit,
  stop and report instead of shipping the precheck half (the prompt half still
  stands).
- When the precheck finds work, Claude's own `preflight --hold` reconciles again.
  That costs time, not tokens, and keeps the two paths identical.
- `tests/test_docs.py` pinned strings stay in the core prompt (≤ 7,500 characters).
- Review with `cm-trust-review`: this changes what every turn reads and what the
  precheck runs on the coordinator host.

## Tests first

- `tests/test_preflight.py`, with fakes for Orca, Linear and GitHub: idle on the
  `1582497c` shape; not idle for each rule in step 3 (one case each); lease ended on
  idle, on not idle without `--hold` and on an exception; lease kept only with
  `--hold` and not idle; exit 3 only for idle; the output has no token field; no
  flush or live call is reachable (patch them to raise).
- `test_cli`: `preflight` is registered and not in `LEASE_COMMANDS`.
- `test_docs`: the prompt names `preflight --hold` before any document read; the
  precheck contains the `test $? -ne 3` form.
- Run `python3 -m unittest discover -s tests -v`.

## Left to the builder

The internal split between `preflight.py` and `__main__.py`, reusing the existing
review and reconcile functions rather than shelling out, the fake shapes, and the
wording of the prompt hand-over within the character budget.

## Merge

One PR. `config/orca-automation.json` and the prompt are reviewed by governance or
merged by the owner. After merge: a scheduled idle tick shows `skipped_precheck` with
exit 3, and the next manual run on an idle day stops within 2–3 requests. Record both
in the token plan's Phase 3 status.
