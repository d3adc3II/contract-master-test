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
   Review rows and scan records in phase `ineligible` (an `owner-merge` PR) are not
   work; a scan retry always is (PR #161 review).
4. Output: `{"idle": bool, "reason": str, "lease": <id or null>, "brief": ...,
   "reconcile": <summary>, "gaps": <gap rows>, "scan": <scan result>, "reviews": <list summary>}`. The
   gap, scan and review-list steps read the registry again after refresh, which may
   fast-forward to a merge that changed it (PR #161 review). No ownership tokens.
5. `finally`: end the lease, unless `--hold` was given and the result is not idle.
   In that case the lease is returned and the turn continues on it. An exception
   always ends the lease and propagates (non-zero exit), never idle. If writing the result
   fails after a kept lease, the CLI ends that lease before the error propagates, so
   the fallback `turn-start` is not refused (PR #161 review).
6. Exit code **3** only for a confirmed idle result. Every other result, including a
   crash, uses another code, so a broken preflight launches Claude.

It never calls `flush`, `flush-one`, any `--live` path, `open-pr`, `codex-merge` or
`review-merge`.

### Precheck (`config/orca-automation.json`)

Append `&& { python3 -m contract_master preflight >/dev/null; test $? -ne 3; }` after
`turn-check`, and raise the automation's precheck timeout from 120 to 900 seconds:
reconcile alone took 420–480 s in 12 turns (2026-12-11 to 12-13), and a precheck that
times out skips the tick. Idle means skip. Because a skipped run is not `completed`, the next tick
(every 2 hours, 12:00–20:00 SGT) checks again for free. The live Orca automation is
updated with the same string after merge, only with the owner's go-ahead, and the
notes record it.

### Prompt (`docs/operations/coordinator-prompt.md`)

The first instruction, before any document read: run `doctor`, then start
`preflight --hold` in the background, writing its JSON to a private file under the
temp directory, and read that file when it finishes (Bash calls stop at 10 minutes and
reconcile already takes about 8). If the result is idle, report one line and stop
without reading anything else: "Idle: nothing for the coordinator; use a chat session
for anything else." If it reports `lease held`, stop with: "A preflight or turn holds
the lease; run again in about 10 minutes." Otherwise keep the returned lease and work from the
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
  preflight's wall time on the host; if it nears 900 s, stop and report before
  changing the live precheck.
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

## Settled in review (owner, 2026-12-13)

1. Precheck timeout 900 s; keep the precheck half (C), because idle ticks then do not
   count as the day's completed run and every 2-hour tick checks for free.
2. Reconcile's 7–8 minutes is out of scope; tracked as a Beads bug.
3. Inside a turn, preflight runs in the background and writes its result to a file.
4. `--hold` hands the lease and outputs to the turn; no second reconcile in a turn.
5. A task blocked on a person counts as work (the full turn runs).
6. A manual run whose reason the manager cannot see stops as idle, with the line above.
7. The precheck's once-a-day rule stays unchanged.
8. A manual run during a scheduled preflight stops with the `lease held` line.

## Left to the builder

The internal split between `preflight.py` and `__main__.py`, reusing the existing
review and reconcile functions rather than shelling out, the fake shapes, and the
wording of the prompt hand-over within the character budget.

## Merge

One PR. `config/orca-automation.json` and the prompt are reviewed by governance or
merged by the owner. After merge: a scheduled idle tick shows `skipped_precheck` with
exit 3, and the next manual run on an idle day stops within 2–3 requests. Record both
in the token plan's Phase 3 status.

## Implementation plan

Executed natively in this worktree (manual manager change: Claude implements
test-first; no subagent implements). Steps use checkboxes.

**Goal:** `preflight [--hold]` reports idle (exit 3) or hands its lease to the turn;
the precheck and the prompt use it.
**Architecture:** a pure `preflight.run(lease_api, steps, hold)` in
`contract_master/preflight.py` with injected step callables, so tests use fakes;
`__main__.py` builds the real steps from the existing functions and maps idle to
exit 3.

### Global constraints

- Core prompt ≤ 7,500 characters (`test_core_is_at_most_half_its_old_size`); it is
  at 7,490 now, so the new text must replace the old turn-start/brief/reconcile steps,
  not add to them.
- Exit code 3 only for idle; every other path keeps today's codes (0 ok, 1 error).
- No ownership token in output; no flush, `--live`, `open-pr`, `codex-merge`,
  `review-merge` reachable from preflight.
- Precheck timeout 900 s; precheck string ends `test $? -ne 3; }`.

### Review focus (each pinned by a test in the task named)

1. `review-refresh` raises `ContractError` (checkout off the base branch): not idle,
   scan skipped, lease handled as usual (Task 1).
2. Reconcile enqueues a TRIAGE comment: the brief said empty, the outbox read after
   reconcile is not (Task 1).
3. `reconcile --summary` falls back to `{"summary_failed": ...}`: not idle (Task 1).
4. A step raises an unexpected exception with `--hold`: lease ended, exception
   propagates, exit is 1, not 3 (Tasks 1 and 2).
5. A gap row with `"current": false`, or the brief `complete: false`: not idle (Task 1).

### Task 1: `contract_master/preflight.py`

**Files:** create `contract_master/preflight.py`, `tests/test_preflight.py`.

**Interfaces (produces):**
- `IDLE_EXIT = 3`
- `idle_reason(brief: dict, reconcile: dict, refresh_error: str | None, gaps: list,
  scan: dict | None, reviews: dict, outbox: list) -> str | None`: `None` means idle;
  otherwise the first failing rule, in the order of design step 3, as a short string
  (`"brief incomplete"`, `"active tasks"`, `"open reviews"`, `"spool files"`,
  `"local handoffs"`, `"queued"`, `"retry"`, `"summary failed"`, `"refresh refused"`,
  `"scan gap"`, `"scan records"`, `"open review rows"`, `"outbox not empty"`).
- `run(lease_api, steps, hold: bool) -> dict`. `lease_api` has `start()` and
  `end(lease)` like `turns.TurnLease`; `steps` has `brief()`, `reconcile(lease)`,
  `refresh(lease)`, `gap(lease)`, `scan(lease)`, `reviews()`, `outbox()`. Returns
  `{"idle", "reason", "lease", "brief", "reconcile", "reviews"}`; `lease` is set only
  when `hold` and not idle.

- [ ] Write `tests/test_preflight.py` with a fake lease API (records start/end calls,
  optional refusal) and fake steps defaulting to the `1582497c` idle shape:
  - `test_idle_shape_is_idle_and_ends_the_lease`: `idle is True`, `reason is None`,
    `lease is None`, one `end`.
  - one `test_not_idle_<rule>` per rule above, each asserting the exact `reason`
    string and that the lease ended (no `hold`).
  - `test_refresh_refusal_skips_scan`: scan fake raises if called; reason
    `"refresh refused"`.
  - `test_triage_comment_after_reconcile`: `brief()["outbox"] == []`, `outbox()`
    returns one row; reason `"outbox not empty"`.
  - `test_hold_keeps_lease_only_when_not_idle`: hold + work → lease returned, no
    `end`; hold + idle → `end` called, `lease is None`.
  - `test_exception_ends_lease_and_propagates`: `reconcile` raises `RuntimeError`
    with `hold=True`; `assertRaises`, one `end`.
  - `test_lease_refused`: `start()` raises `ContractError` → `{"idle": False,
    "reason": "lease held"}`, no step called.
  - `test_output_has_no_token`: `"token"` absent from `json.dumps(result)`.
- [ ] Run `python3 -m unittest tests.test_preflight -v`: fails on import.
- [ ] Implement `idle_reason` and `run` (`try`/`finally` around the steps; catch
  only `ContractError` from `refresh`).
- [ ] Run the same command: passes. Commit.

### Task 2: CLI wiring and exit code

**Files:** modify `contract_master/__main__.py`, `tests/test_preflight.py`.
**Consumes:** Task 1's `run`, `IDLE_EXIT`.

- [ ] Add tests: `test_cli_registers_preflight` (`"preflight"` in `COMMANDS`, not in
  `LEASE_COMMANDS`, parser accepts `--hold`); `test_main_exits_3_only_when_idle`
  (patch `run` to return `{"idle": True}` → `SystemExit` code 3 and JSON printed;
  `{"idle": False}` → no exit); `test_no_write_paths_reachable` (patch
  `Outbox.flush_all`, `Outbox.flush_one`, `github_writes`, `review_merge` to raise, run
  `preflight` through `run()` with fakes: no raise).
- [ ] Run: fails.
- [ ] Add `"preflight": ()` to `COMMANDS`, `--hold` to its parser, and in `run()`
  build `steps` from `brief.turn_brief`, `Intake(...).reconcile` +
  `summarize_reconcile`, `review_refresh`, `review_gap`, `review_scan`,
  `summarize_reviews(engine.list())`, `brief.outbox_rows` (read transaction), passing
  a namespace with `lease` and `registry` where those functions read `args`. In
  `main()`, after printing, `sys.exit(IDLE_EXIT)` when the command is `preflight` and
  the result is idle. Regenerate the prompt's command sheet (`syntax_sheet()`).
- [ ] Run `python3 -m unittest tests.test_preflight tests.test_docs -v`: passes.
  Commit.

### Task 3: prompt, `orca.md`, automation config

**Files:** modify `docs/operations/coordinator-prompt.md`,
`docs/operations/orca.md` ("Scheduled coordinator runs"),
`config/orca-automation.json`, `tests/test_docs.py`, this plan's status line in
`coordinator-token-reduction.md` (Phase 3 item 2).

- [ ] Change pins in `tests/test_docs.py`: replace "run `turn-brief` before any other
  read" with "run `doctor`, then `preflight --hold` in the background before any other
  read"; keep "If the brief says `\"complete\": false`" and "never as verified
  absence"; add the two stop lines from the design verbatim; add "If `preflight`
  fails, run the turn without it" and "do not rerun `turn-start`, `turn-brief`,
  `reconcile` or the review commands". New `test_precheck_runs_preflight`: the config
  precheck ends `test $? -ne 3; }` and `precheck_timeout_seconds` is 900; `orca.md`
  names exit 3 and the 900 s timeout.
- [ ] Run: fails.
- [ ] Rewrite the prompt's opening, Lease and "Brief and reconcile" sections to the
  design (fallback: on `"ok": false` from preflight, start the turn the old way with
  `turn-start`, `turn-brief`, reconcile and the review commands). Stay ≤ 7,500
  characters. Update `orca.md` and the config (`precheck`, new
  `precheck_timeout_seconds: 900`, a dated note).
- [ ] Run `python3 -m unittest discover -s tests -v`: all pass. Commit.

### Task 4: review and PR

- [ ] `cm-trust-review` on the branch diff (subprocess calls, lease, precheck).
- [ ] Push the branch, open the PR with the `pr` skill; ask the owner before
  editing the live automation (`orca automations edit ... --precheck ...
  --precheck-timeout 900`) and before the first measured precheck run.

## Outcome (2026-12-13)

PR #161 merged as `b023369`. A timed `preflight` on the coordinator checkout took
447 s, found the coordinator idle and exited 3. Orca refused the 900 s precheck
timeout (at most 600 s), so the owner chose 600 s; the live automation was edited to
the merged precheck with that timeout. About 150 s of headroom remain, and a faster
reconcile is tracked as Beads `contract-master-cu9`.
