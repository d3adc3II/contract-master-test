# Bot precheck: wake Ops watch and PR desk only when findings change

Manual manager change (`docs/policies/skills.md`, "Manual manager changes").

## Why

The token audit of 2026-12-09 showed Ops watch spent 14.4M tokens and PR desk 7.0M in
48 hours, mostly on runs that ended in NO_REPLY or an all-clear line. Their checks are
plain commands. A script can run them and start the agent only when there is something
new to say.

## Goals, non-goals, anti-goals

- **Goal:** a scheduled Ops watch or PR desk run starts an agent only when its findings
  differ from the previous run's, or (Ops watch) when the 08:00 daily summary is due.
- **Non-goal:** changing what the bots report or their prompts; filtering event runs
  (Orca runs a precheck only before scheduled runs).
- **Anti-goal:** a broken check that silently hides a problem. Any script error wakes
  the bot.
- The bots stay read-only. The script writes only its own state file.

## Approaches

| Option | Trade-off | Verdict |
|---|---|---|
| `scripts/bot_precheck.py`, stdlib, unit-tested, state file per mode | small, testable, versioned | **chosen (owner, 2026-12-09)** |
| New manager command `bot-check` | widens the coordinator-only command surface and its drift tests for a bots-only need | rejected |
| Shell one-liners in each automation's `--precheck` | no review, no tests, hard to keep state, fails silently | rejected |

## Design

`python3 scripts/bot_precheck.py ops|prs [--state-dir DIR]`, run by Orca as the
automation's precheck, from the bot's folder, so it uses absolute paths to this
checkout.

- **Exit codes:** 0 = start the agent, 1 = skip. Any exception, timeout of a sub-command
  or unparsable output prints the reason to stderr and exits 0.
- **Findings** are short stable strings (IDs and states, no timestamps), sorted and
  compared with the last run's set saved in `~/.local/state/contract-master/
  bot-precheck-<mode>.json`. A new or resolved finding wakes the bot. The state file
  is written only after the comparison, so a crash re-wakes rather than skips.
- **ops:** `contract_master doctor` blockers; active tasks from `contract_master
  tasks` (phase, attempt, blocked, needs_replan), plus a task idle past a threshold
  (a finding that appears once, when the threshold is crossed); the coordinator
  automation disabled or without a run in the last 26 hours (`orca automations
  show/runs`). Wake also on the first run on or after 08:00 Asia/Singapore each day.
  Workers gone without `worker_done` are covered by the task phase findings; the
  agent still checks Orca itself once woken.
- **prs:** for each GitHub repository in `config/registry.json`, open PRs via `gh`:
  head SHA with any pending or failed check suite, and a human's latest
  `CHANGES_REQUESTED`. Newly merged `task/…` PRs since the last run are a finding;
  whether the Linear issue is Done is left to the woken agent.

## Rollout (after merge)

- Ops watch hourly: `orca automations edit b70ed51c… --precheck "python3
  <checkout>/scripts/bot_precheck.py ops" --precheck-timeout 120`, then enable.
- PR desk readiness: same with `prs`, schedule every 30 minutes on weekdays
  09:00–18:00, then enable.
- PR desk GitHub events (`bcb8b7f0…`) stays disabled: a precheck cannot filter it.
- Record the prechecks in `docs/operations/orca.md`, "Advisory bots".
- Check after a day: `orca automations runs --id …` shows `skipped_precheck` for quiet
  runs.

## Left to the builder

Idle threshold value, exact `gh` fields, state-file format, test fixtures (sub-commands
are injected so tests run without `gh`, Orca or the manager database).

# Implementation plan

Execution: Native (manual manager change; repo rules forbid Claude subagents implementing).
Owner approved the design above on 2026-12-09.

**Goal:** `scripts/bot_precheck.py` exits 0 only when Ops watch or PR desk has something new.
**Architecture:** pure functions build finding sets from injected command output; `main` compares them
with a JSON state file and returns the exit code. All sub-commands go through one `run(argv) -> dict|list`.
**Tech stack:** Python 3.12 stdlib only (`zoneinfo`, `subprocess`, `json`), `unittest`.

## Global constraints

- Exit 0 = start the agent, 1 = skip. Any exception: message on stderr, exit 0, state file untouched.
- State: `~/.local/state/contract-master/bot-precheck-<mode>.json`, overridable with `--state-dir`.
- Findings are strings with no timestamps; sorted lists in the state file.
- Daily summary (ops only): first run on or after 08:00 `Asia/Singapore` each calendar day.
- Coordinator automation id `c0e63d16-c147-40b2-bb1b-5698891f2ff0`; stale after 26 hours.
- Orca CLI: `orca` from `PATH`, else `/home/d3/.config/orca/cli/bin/orca`. Sub-command timeout 50 s.
- No writes anywhere except the state file.

## Deviation from the design (builder's call)

`tasks` and `turn-brief` expose no per-task timestamp, so the "idle past a threshold" finding is
dropped. A stuck task keeps its finding unchanged and is reported by the 08:00 daily summary run.

## Review focus

1. First run, no state file: wakes (every finding is new) and writes the state.
2. `turn-brief` returns `complete: false`: finding `brief:incomplete`, not a crash.
3. `gh` fails for one repository: whole run errors, exit 0 (fail toward waking).
4. A merged `task/…` PR ageing out of the query window must not wake the bot.
5. Corrupt state file: treated as an error, exit 0.

### Task 1: findings and decision

**Files:** create `scripts/bot_precheck.py`, `tests/test_bot_precheck.py` (load the script like
`tests/test_coordinator_cost.py` does).

**Interfaces (produced):**
- `ops_findings(run, now) -> set[str]`: from `python3 -m contract_master doctor` (`result.blockers` → `doctor:<text>`),
  `python3 -m contract_master turn-brief` (`task:<id>:<phase>:a<attempt>` plus `:blocked` / `:replan`;
  `review:<key>:<phase>:<head_sha[:12]>`; `spool:<n>` when non-empty; `brief:incomplete`), and Orca
  (`automations show <id> --json` → `coordinator:disabled`; `automations runs --id <id> --limit 1 --json` →
  `coordinator:stale` when the newest `scheduledFor` is over 26 h old, `coordinator:<status>` when it is not
  `completed`, `running`, `dispatched` or `skipped_precheck`). `now` is epoch seconds.
- `prs_findings(run, repos) -> set[str]`: per repo, `gh pr list --repo R --state open --json
  number,headRefOid,statusCheckRollup,latestReviews`: `pr:R#n:<sha[:12]>:pending|failed` when any rollup
  item is not finished/successful (treat `SUCCESS`, `NEUTRAL`, `SKIPPED` as fine), `pr:R#n:changes-requested`
  when a latest review has state `CHANGES_REQUESTED`; and `gh pr list --repo R --state merged --search
  "head:task/" --json number --limit 10` → `merged:R#n`.
- `decide(mode, findings, state, now) -> tuple[bool, dict]`: wake when a finding is new; when a non-`merged:`
  finding disappears; or (ops) when the daily summary is due. New state =
  `{"findings": sorted(findings), "daily": "<YYYY-MM-DD SGT of last daily wake>"}`.
- `repos(registry_path) -> list[str]`: keys of `repositories` in `config/registry.json`.
- `main(argv, run=None, now=None) -> int`.

- [ ] Write the tests: `test_ops_findings_from_doctor_brief_and_coordinator` (one blocker, one blocked task
  at attempt 2, a disabled coordinator, run 27 h old → exactly those four strings),
  `test_incomplete_brief_is_a_finding`, `test_prs_pending_failed_changes_requested_and_merged`,
  `test_decide_wakes_on_new_and_resolved_but_not_on_aged_out_merged`,
  `test_daily_due_once_after_0800_singapore` (07:59 SGT no, 08:00 yes, second run same day no),
  `test_main_first_run_wakes_and_writes_state`, `test_main_unchanged_skips` (returns 1),
  `test_main_error_wakes_and_keeps_state` (run raises → 0, state file unchanged),
  `test_main_corrupt_state_wakes`.
- [ ] Run `python3 -m unittest tests.test_bot_precheck -v`: fails (module missing).
- [ ] Implement `scripts/bot_precheck.py` with the interfaces above; default `run` uses `subprocess.run`
  with `timeout=50`, `check=True`, cwd = the checkout root, and parses stdout as JSON, unwrapping
  `{"ok": true, "result": …}`.
- [ ] Run `python3 -m unittest discover -s tests -v`: all pass.
- [ ] Live dry check: `python3 scripts/bot_precheck.py ops --state-dir "$(mktemp -d)"; echo $?` → 0 (first run),
  then the same `--state-dir` again → 1. Same for `prs`.
- [ ] Commit.

### Task 2: docs and pinned text

**Files:** modify `docs/operations/orca.md` ("Advisory bots"), `tests/test_docs.py`.

- [ ] Add a test in `tests/test_docs.py` asserting `orca.md` contains `scripts/bot_precheck.py ops`,
  `scripts/bot_precheck.py prs` and `skipped_precheck`.
- [ ] Run it: fails.
- [ ] Update the Advisory bots table and text: Ops watch and PR desk readiness run with the precheck;
  PR desk readiness every 30 minutes on weekdays 09:00–18:00; the GitHub events automation stays disabled
  because Orca runs a precheck only before scheduled runs; skipped runs show as `skipped_precheck`.
- [ ] Run the full suite: all pass. Commit, push, open the PR.

### Rollout (after merge, owner-visible Orca changes; ask before running)

See "Rollout" in the design above. Not part of the PR.
