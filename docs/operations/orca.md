# Orca coordination and recovery

Verified against installed Orca **1.4.235**, using its own version-matched guides
and command help on 2026-10-25, and rechecked on installed **1.4.240** (2026-10-25)
and **1.4.243** (2026-10-29: Linear listing, pagination and full reads; pilot gate 4);
**1.4.274** (2026-11-26) changed the remote worker start route to `--on` (see
[below](#deepseek-workers-on-the-paired-alma-worker-server)).
Re-read the installed guide after upgrades. Resolve the executable once:
`ORCA_CLI_COMMAND`, otherwise `orca-dev` in an advertised dev session, otherwise
`orca-ide` on Linux. Never use Linux's bare GNOME `orca`. The Python adapter
follows this resolution and never switches builds on failure.

## Intake and scheduling

No Orca automation existed at bootstrap. `config/orca-automation.json` records the
one Orca-owned schedule. It was installed at pilot gate 7 as automation
`dc0657b8-923e-4d65-a57f-0a1d8b8ab4a9` on NTNSG-RH1 (every ten minutes) and moved
on 2026-11-03 to `c0e63d16-c147-40b2-bb1b-5698891f2ff0` on ntnsg-rh3 (once a day
since 2026-12-01, fresh session per run; since 2026-12-12 ticks at 12:00-20:00 SGT
every two hours, raised on 2026-12-16 to up to two completed turns a day). 1.4.281+ also exposes Linear
event triggers (`linear.issue_created`, `linear.issue_moved`) used by the advisory
Intake desk bot, though Orca starts nothing
for the owner's own Linear changes. Full reconciliation remains the working intake path.
A future existing webhook can wake the **same** coordinator;
it must fetch current issues and call the same manager, not create another scheduler.
No webhook server, cron daemon or autonomous harness poller is installed here.

`python3 -m contract_master reconcile --lease <lease>` is a one-shot read/triage pass. It uses
`linear list-issues --project UUID --workspace UUID` and full issue reads, pages
listings, rejects partial/capped required context and revisits stored waiting
snapshots. It enqueues comments locally; `flush-one` (or `flush` to drain until
`empty`, `offline`, or `uncertain`) is the separate serialized writer, and
`validate-issue <ISSUE>` validates an issue read-only against registry policy before
approval. All are suitable for a bounded Orca coordinator turn.

A failed or incomplete provider read (`ProviderError`) says nothing about the
issue. That issue is skipped with `retry: true` in the output: no triage comment,
no fencing of its active task. Other issues continue; a failed project listing
still aborts the pass. Coordinators should surface issues that keep returning
`retry`, since they never receive a triage comment.
An issue whose refresh fails is excluded from stored-snapshot reconsideration in
that pass; the old snapshot stays available for recovery, but cannot newly queue
work while its current scope or dependencies are unreadable.

Live reads of new issues D3S-99 and D3S-100 verified the provider relation shape:
`type: blocks`, `direction: inbound`, `relationship: blockedBy` blocks execution;
`direction: outbound`, `relationship: blocks` identifies a downstream issue.
The adapter normalizes these fields and tests them; ambiguous shapes fail closed. Scheduled intake
is eventual (up to its cadence); it does not claim instant push notification.

### Scheduled coordinator runs

The automation's precheck (recorded in `config/orca-automation.json`) skips a tick
unless the checkout is a clean `main`, `doctor` has no blockers, and **no other run
of the automation is still `dispatched`**. Orca does not serialize runs: on
2026-10-29 it started run 106 while run 105 was mid-task, and both coordinators
held the same owner token. A run is marked `dispatched` only after its precheck, so
the check does not see itself; an unreadable run list also skips the tick.

The same run-list check makes the schedule retry: ticks fire at 12:00, 14:00, 16:00,
18:00 and 20:00 SGT, and a tick is skipped once two runs (scheduled or manual) that
started at or after 12:00 SGT today are `completed`. A tick skipped for a busy checkout
(a feature branch or uncommitted files, as on 2026-12-11 and 2026-12-12) therefore
delays the day's turns instead of losing them; `failed` runs do not count. Do manual
work in a separate worktree, never in the coordinator's checkout.

Run status alone is not enough: Orca marks a **manually started** run `completed`
while its session is still working, so on 2026-10-30 scheduled runs 133 and 134
started alongside manual run 132 (both stood down by hand). Every coordinator turn
therefore holds the manager's **turn lease** (`turn-start`, `turn-renew`,
`turn-end`; table `turn_lease` in the manager database), and the precheck ends with
`python3 -m contract_master turn-check`, which exits non-zero while a lease is live.
A second turn's `turn-start` is refused. Every leased write that commits extends the
lease, so a lease left by a crashed turn expires 60 minutes after its last leased write
or renew; a turn that finds its lease lost stops manager/provider
writes. It may only preserve an already-returned not-sent receipt in the temporary
spool described below before stopping; it cannot record a manager HANDOFF.

After `turn-check`, the precheck runs `python3 -m contract_master preflight`
([plan](../plans/preflight-idle-skip.md)). It takes the lease, runs the brief,
`reconcile --summary` and the governance refresh, gap and scan steps without Claude,
and ends the lease. `preflight` exits 3 only when nothing is open, queued, retried or
pending in the outbox (an `ineligible` governance record, such as an `owner-merge`
PR, is not work); the precheck then skips the tick, and because a skip is not
`completed` the next tick checks again. Any other exit, including a crash, starts the
turn. Reconcile alone takes 7 to 8 minutes (preflight took 447 s on 2026-12-13), so the
precheck timeout is 600 s (Orca allows at most 600 s). A precheck that times out skips the
tick, which Sweepie reports as a missed coordinator run; the fix is a faster
reconcile (Beads `contract-master-cu9`). A turn,
scheduled or manual ("Run now" skips the precheck), starts with `turn-claim`, then
`preflight --hold` when nothing was claimed, and stops at once when it is idle.

Scheduled runs inherit no 1Password session. `open-pr`, `codex-merge` and
`review-merge --live` read the
service account token from the owner-only file `~/.config/op/contract-master-sa-token`
(override with `CONTRACT_MASTER_OP_TOKEN_FILE`) and pass it only to `op`; a file
readable by group or others is refused. It never goes into the prompt or argv.
Each finished run leaves its Claude terminal open; close old ones when convenient.

### Coordinator role guard

Claude plans and decides; it does not implement, commit or merge. The shared
`.claude/settings.json` runs `python3 -m contract_master.guard` before every
Edit/MultiEdit/Write/NotebookEdit/Bash/Monitor/Agent/Task/Workflow call, and every call to a Linear
or GitHub MCP server, in every Claude session in this checkout.
The guard acts only while a coordinator turn holds a live turn lease in
`.state/manager.sqlite3` (from `turn-start` to `turn-end`, or until a crashed turn's
lease expires); otherwise every call passes. A missing or unreadable database counts as
no turn, since `turn-start` would fail on it too. Orca does not let a Claude automation
pass `--settings` (its extra arguments allow only `--model`, `--effort` and `--add-dir`),
so the lease, not a launch flag, marks a turn, and the automation needs no change.
During a turn the guard (exit 2 blocks the call and tells Claude why):

- allows file writes only under the temp directory (spec, body and report files);
- allows only read-only subagents (`Explore`, `Plan`, `claude-code-guide`, `web-fetch`), and
  no Workflow, whose script can start any subagent;
- allows only the read tools of a GitHub MCP server (`get_*`, `list_*`, `search_*` and the names in
  `GITHUB_READ_TOOLS`);
- blocks `git commit`, `git push` and `gh pr merge` (the manager's `open-pr` and
  `codex-merge` do their own pushes and merges and are not affected);
- blocks `--agent claude…`/`--provider claude…`, so no work goes to another Claude;
- allows `worker-start` only with `--on <environment> --agent <agent>` of an enabled
  DeepSeek runner referenced by `config/registry.json`, and fails closed when the
  registry cannot be read;
- blocks `sqlite3` and any other program that names `.state/manager.sqlite3`, except
  the manager CLI itself; read state with `tasks`, `show`, `outbox-list`,
  `review-list --summary` and `review-show`;
- blocks a call whose check fails with an error.

It also looks inside `if`, `for`, `{ }` and `bash -c`, and past options such as `gh -R <repo>`.
It does not look into `eval`, backticks, a `$( )` inside double quotes, shell functions, `sudo`,
`xargs`, script files or `gh api`: it is a guard rail for an honest agent, not a sandbox.

A refused `worker-start` never reached Orca: no Dispatch exists, so fix the flags and
start once. A manual coordinator turn is guarded the same way once it runs
`turn-start`. Outside turns, sessions get the rules as text through
`docs/agents/claude-role.md`, which `CLAUDE.md` imports.
While any turn lease is live, every Claude session in this checkout is guarded,
including a person's chat session on the coordinator host (so Linear writes from chat
are also blocked until `turn-end` or lease expiry); that matches the precheck's
clean-`main` rule. To release a lease
left by a crashed turn, wait for it to expire rather than deleting it.

The same settings file runs `python3 -m contract_master.followup_hook` on every
`UserPromptSubmit`. When the session's transcript shows a successful `turn-end` (its
result says `"released": true`) after a `turn-start`, `turn-claim` or `preflight` that
opened the turn, and none of them later, the person sees a warning to start a new session or run `/clear` (or
`/compact` or `/effort low` before a small clean-up), and Claude gets one line saying
the same. It only warns: the prompt always runs, and any error exits 0 with no output.
A grep, a quoted command or a refused call does not count, so chat sessions are not
warned. Run 833 shows why: twelve follow-ups after `turn-end` cost 88% of its session.

### Precheck lease

The precheck ends with `preflight --hold` (D3S-266, [plan](../plans/preflight-precheck-hold.md)).
It deletes the old `~/.local/state/contract-master/preflight-hold.json` first, then writes the
new result to a `.part` file and renames it, so a reader never sees partial JSON. Idle (exit 3)
fails the precheck, so no turn starts, and `preflight` releases the lease itself. Work keeps the
lease and starts the turn.

The turn runs `turn-claim` (D3S-283, [plan](../plans/precheck-lease-claim.md)), which
renames the file to `preflight-claimed.json`, so only one session gets it, and refuses a
lease that is no longer live. On `"claimed": true` the turn uses the claimed file's `brief`,
`reconcile`, `gaps`, `scan` and `reviews` instead of rerunning them; otherwise it runs
`preflight --hold`. "Run now" skips the precheck, so a manual run usually claims nothing.
Orca marks a manual run `completed` at the agent's first pause, so its saved output can stop
at "preflight is running" although the session finishes later: read the session's terminal
or transcript for the outcome. A turn that never finishes leaves its lease to expire 60
minutes after its last leased write, which can block the next tick for up to an hour. The
precheck timeout is Orca's 600 s cap; measure the work path on ntnsg-rh3 before a live edit.

## Advisory bots

Orca bots (installed Orca **1.4.281**) watch the workflow for the owner. They are
advisory: each reads and reports to its owner's chat only. A bot never writes Linear
(no comments, labels, status or description edits), never comments on, reviews,
approves or merges a pull request, never releases a worker and never deletes a
workspace. Bots hold no manager token and are not in the
[ownership table](../policies/workflow.md#boundaries). A bot finding is a hint, like
a notification: the coordinator still reads current state before acting. The
read-only boundary lives in each bot's `SOUL.md` and automation prompt; no setting
enforces it, so review both before widening a bot.

Created 2026-12-03 on ntnsg-rh3 (`~/.orca/bots/<name>`), all times Asia/Singapore.
As of 2026-12-07, PR desk and Sweepie (named Ops watch until D3S-295) run on Antigravity and the other bots on
Codex; the agent only reports and plays no part in task verification:

| Bot | Automation | Wakes on | Reports |
|---|---|---|---|
| Intake desk | `8c4e078c-1cbe-4f42-8d1c-1c1fa1b596c6` | weekdays 08:00 | `needs-approval` issues and their age, `allowed_scope` missing pinned test files, stale, duplicate or unassigned backlog; milestone drift: open project issues with no milestone while the project has an open one, a milestone past its target date, a milestone with no open issues |
| Intake desk | `10891a78-8939-40b3-9c1a-e9dba4550207` | `linear.issue_created`, `linear.issue_moved` in D3S | the same checks for that issue |
| PR desk | `b131debd-c1bc-43b6-a927-e38048cdbeba` | weekdays 09:00-18:00, every 30 minutes, when the `prs` precheck finds a change | every check suite on each open PR's head SHA, a human's `CHANGES_REQUESTED`, merged `task/…` PRs still awaiting Claude's final confirmation |
| PR desk | `bcb8b7f0-def8-446c-a5fd-187f442040af` | `github.pr_opened`, `github.ci_failed`, `github.review`, `github.pr_merged` in the six registered repositories | the same checks for that PR |
| Sweepie | `b70ed51c-dead-49f0-8810-2261c46c2e46` | hourly, when the `ops` precheck finds a change or the 08:00 summary is due | `doctor` blockers, workers gone without `worker_done`, escalations, idle tasks, a missed coordinator run; pending Orca skill updates on RH3; alma-worker unreachable or its Orca version differing from RH3 or the pve-orchenv pin; the upgrade gate's last outcome, or an RH3 version that did not come through it; the last checkout sweep (below); once a day RH3's Orca version; RH1 retired from drift monitoring |
| Owner briefing | `1595e58f-8cbc-4795-b148-be1a515f361d` | weekdays 08:30 | one briefing built from the three bots above |

Event automations use `--results-to chat`: the default for an automation that only
events start answers in the issue or PR thread, which would be a write. Orca starts
nothing for the owner's own Linear changes, so issues Claude writes in a chat (as the
owner) reach Intake desk only through its 08:00 check. `github.ci_passed` and
`github.ci_finished` follow one named PR only, so PR desk's schedule covers passing
checks.

Sweepie and PR desk's schedule start an agent only when there is something new.
Their automations run a precheck (`--precheck-timeout 120`): `python3
<checkout>/scripts/bot_precheck.py ops` and `python3 <checkout>/scripts/bot_precheck.py prs`
([plan](../plans/bot-precheck.md)). The script runs the routine checks read-only, compares
its findings with the previous run's (state in `~/.local/state/contract-master/`), and
exits 0 to start the agent on a new or resolved finding, or for Sweepie's first run
on or after 08:00; otherwise it exits 1 and Orca records the run as `skipped_precheck`.
The `ops` mode also validates `orca --version` and reads `orca skills update --all --dry-run --json` on RH3
(findings `skills:rh3:<skill>:<change>`). It asks alma-worker only for
`orca status --environment alma-worker --json` and reports `orca:alma-worker:unreachable`,
`orca:skew:rh3=<v>,alma-worker=<v>` when the two versions differ, and
`orca:pin:alma-worker=<v>,pve-orchenv=<v>` when the version differs from
`worker_host_orca_version` in the local pve-orchenv checkout's `origin/main` (as last
fetched; not compared when that checkout is unreadable). RH1 is retired from drift monitoring: no SSH probes,
version comparisons or skill checks run against it. Previously recorded RH1 findings age out
as resolved on the next successful precheck.
Any other script error starts the agent. Orca runs a precheck only before scheduled runs, so
the GitHub events automation (`bcb8b7f0…`) cannot be filtered and stays disabled; the
30-minute schedule covers it. "Run now" bypasses the precheck.

Docs upkeep and Security check stay separate bots. The schedules of the replaced
single-purpose bots (Workspace cleanup, the monthly D3space backlog report) were
disabled on 2026-12-03; Backlog cleanup, Project briefing, OrcaUP and Pull request
review had none active. A bot is never a second scheduler for tasks: only the
coordinator automation above triages, plans and dispatches.

## Checkout sweep

`scripts/sweep_checkouts.py` removes finished task checkouts from `contract-master-tasks`
and clean finished or stale non-root branch workspaces across Orca-registered repositories
([plan](../plans/sweepie.md), [ADR 0002](../adr/0002-scripted-checkout-removal.md),
[ADR 0003](../adr/0003-scripted-workspace-cleanup.md)). It is a plain script, not a bot.
It only reports unless given `--delete` (task checkouts) or `--delete-workspaces` (non-root
branch workspaces; `--skip-repo <name>` opts a repository out), keeps anything it cannot
check, and never removes root checkouts, folder workspaces, or ownership rows. After a task
checkout removal it hides the checkout's project in Orca, because Orca has no command that
forgets one; non-root branch workspaces are removed with `orca worktree rm` (adding
`--delete-branch` when the PR merged or closed).

A systemd user timer on RH3 runs it on the 1st, 11th and 21st at 07:00 Singapore time.
Install it once, from the trusted checkout:

```sh
cp scripts/sweepie/sweepie.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now sweepie.timer
systemctl --user start sweepie.service   # first report
```

The result is `~/.local/state/contract-master/sweep-result.json`: `removable`, `removed`,
`kept` with a reason for each, `workspaces` (`removable`, `removed`, `kept`), `idle`
workspaces (root checkouts and folder workspaces with no file change for 14 days) and
`disk_free_gb`. It is saved after each removal, so a killed run still shows what it removed. The
`ops` precheck turns it into findings for Sweepie: `sweep:never-ran`, `sweep:missed` (no
run for 12 days), `sweep:failed`, `sweep:not-hidden:<n>` and `sweep:list:<digest>`, which
changes when any task checkout or workspace list does. Sweepie then reads the file and reports it.

After two reported runs the owner turns removal on with `systemctl --user edit
sweepie.service`:

```ini
[Service]
ExecStart=
ExecStart=/usr/bin/python3 scripts/sweep_checkouts.py --delete --delete-workspaces
```

## Orca upgrades on RH3

alma-worker comes first: it must run the new version, applied from the pve-orchenv pin, and be
[probed](runner-verification.md#alma-worker-upgrade-probe-isolation-result). Then
[`scripts/orcaup/rh3-swap.sh`](../../scripts/orcaup/rh3-swap.sh) swaps the app on RH3. It is the
only swap script, for every version: never copy or edit an older one from `/opt/orca`, because
some have no gate (2026-12-22: 1.4.319 was installed that way, D3S-312). With the new AppImage
staged at `/opt/orca/orca-linux.AppImage.staged-<new>`, from an up-to-date `main` checkout:

```sh
sudo install -m 0755 -o root -g root scripts/orcaup/rh3-swap.sh /opt/orca/rh3-swap.sh
sudo systemd-run --collect --unit=orcaup-rh3-swap /usr/bin/bash /opt/orca/rh3-swap.sh <new> <sha256>
```

The result is in `/opt/orca/rh3-swap-result-<new>.log`. The swap script calls the gate as `d3`
from its own systemd unit, never from an Orca worker: it calls `freeze` after the checksum
and before stopping Orca, and `unfreeze` after the readiness check passes
([plan, Part A2](../plans/host-maintenance-bot.md)):

1. After the checksum, before stopping `orca-serve.service`:
   `python3 scripts/orca_upgrade_gate.py freeze --target <new>`. Non-zero: abort the
   swap. The coordinator was left or put back enabled, unless a reason says it may still
   be disabled (or was already): then a person checks RH3 and runs
   `orca automations edit c0e63d16-c147-40b2-bb1b-5698891f2ff0 --enabled`.
2. After its readiness check passes: `python3 scripts/orca_upgrade_gate.py unfreeze
   --target <new>`. Non-zero: the coordinator stays disabled for a person, unless a
   reason says it is or may be enabled. `unfreeze` is safe to repeat: it never enables a
   coordinator that someone else may have disabled since; a person then enables it with
   the command above and runs `unfreeze` again.
3. After a rollback, or a stop failure, it does not unfreeze. A person checks RH3 and
   runs `unfreeze --target <running version>`. The same holds for every other abort after the
   freeze.

`check --target <new>` prints the same reasons without changing anything.
`record-probe <dispatch-id>` records a passed alma-worker probe. The outcome is in
`~/.local/state/contract-master/orca-upgrade.json`; Sweepie reports it as
`upgrade:<target>:<outcome>` until it is `done`. The file also keeps `gated`, the last version
upgraded through the gate. When RH3 runs any other version, Sweepie reports
`upgrade:ungated:rh3=<version>`: somebody skipped the gate. The finding stays until the next
upgrade that goes through the gate; a rollback does not clear it. While the coordinator is frozen
for a version, Sweepie reports only the unfinished outcome for that version.

## Renovate runner

`python3 scripts/renovate_run.py --live` runs the pinned self-hosted Renovate once for `d3hl`
and once for `d3-corp` ([plan](../plans/renovate-runner.md), D3S-190) as the GitHub App
`d3hl-renovate`. It creates or updates a Dependency Dashboard issue in each product
repository. For a dashboard-only repository its token cannot push code or open a pull request,
so ticking a box on that dashboard does nothing. Without `--live` it is a dry run that writes
nothing, and every token is read-only.

Repositories listed in an installation's `pull_requests` (`subscription-tracker` and
`corp-integrated-dashboard`, D3S-191,
[design](../plans/renovate-runner.md#pull-requests-for-registered-repositories-d3s-191)) get pull
requests only when the command adds `--pull-requests`; without it they stay dashboard-only. With
the flag they run in a second container, `renovate-<owner>-pr`, with its own log
`<owner>-pr.log`, and only `--live --pull-requests` gives that run a token that may write code,
pull requests and commit statuses, in those repositories only. Renovate sets a status on every
branch it creates, and GitHub refusing it ends the repository as `repository-changed` with a
branch but no pull request, so the App needs "Commit statuses: read and write" on every
installation before a `--pull-requests` run (missing on 2026-12-19). Plain `--live` asks for no
statuses. Its forced settings are the common `force` without the
top-level dashboard approval, plus `pull_request_force`: GitHub-signed commits (`platformCommit`)
and the npm manager only. Its `pull_request_rules` are ordinary settings, so Renovate's own
vulnerability-alert rules survive: they open the weekly patch/minor group and keep majors,
lockfile maintenance and every other update type behind dashboard approval. There, an open App
pull request is fine only on a `renovate/` branch; in every other repository it is a problem. To
prove the rules before turning them on, dry run with
`RENOVATE_RUN_LOG_LEVEL=debug python3 scripts/renovate_run.py --pull-requests`.

The JSON report names every problem and the exit code is 0 only when every repository is
fine; a repository without `renovate.json` is skipped (`disabled-no-config`). Logs are in
`~/.local/state/contract-master/renovate/`. Version, image digest, repositories and forced
settings are in `config/renovate-runner.json`. A new version needs a new digest and another
look at the forced `vulnerabilityAlerts`, which replaces Renovate's defaults.

One Orca automation, `649f8b2f-c95e-4941-9720-092b2b8ebf95` (Mondays 10:00 Asia/Singapore),
starts it with an agent that runs that one command and reports the result. Renovate has no
scheduler of its own. It was created disabled on 2026-12-17 and enabled on 2026-12-18, after
the owner-approved first `--live` run that morning passed for every repository.

If one listed repository is missing from the App's installation, GitHub refuses the token for
that whole organization (422) and the report says so.

### Merging Renovate's pull requests

Repositories with an enabled `dependency_review` block (`subscription-tracker` and
`corp-integrated-dashboard`) merge Renovate's PRs through the `review-*` steps
([workflow](../policies/workflow.md#dependency-prs), D3S-191). Only the runner's
`pull_requests` repositories get such PRs, and only the weekly patch/minor group. The automation
has run `--live --pull-requests` since 2026-12-19. The first PR (subscription-tracker #23) merged
that day through the `review-*` steps, and its record is `done`; subscription-tracker #25 merged
on 2026-12-21. `corp-integrated-dashboard` was enabled at the owner's request on 2026-12-21.

## Durable authority

The manager SQLite database is local to one coordinator host, with WAL, full
synchronous writes, transaction fencing, unique active issue/revision and exclusive
canonical workspace path. Concurrent coordinators must share this exact database;
different database copies are not a distributed lock. Do not place it on an
unsupported network filesystem. Back up database, bundles and preserved workspaces
together using SQLite's online-backup API or while the coordinator is quiescent.
Execution policy (scope, check argv, runner and documentation requirements) is
snapshotted and digested per task, so config edits cannot change retry commands.
Tokens and database access remain coordinator-only. No ownership expiry steals a
workspace. Interrupted work resumes its existing task, token, branch and bundle.

Persist Orca Run/Task/Dispatch/request receipts on the task. A prepared attempt has
a durable `dispatch_request_id` **before** launch. A crash before/after launch is
recovered with that identity and Orca's receipt lookup; never issue a fresh start.
The manager API generates no live worker process; only Orca owns placement and launch.

## Documented coordinator sequence (activation only)

These are command forms, not commands to run during bootstrap. Load
`skills get orchestration --json`, and its placement reference before creating
worktrees. Use exact IDs/flags from that execution host's receipts.

1. Discover `status --json` and recover the recorded Run with `orchestration run-use`.
   Use `run-create --objective ...` only when no corresponding Run exists. A Run
   is a namespace/inbox, not a scheduler.
2. Claim a separate target workspace in the manager. Use Orca's worktree placement
   capability, target repo/base and validated setup policy. Never share an editing
   workspace between concurrent tasks. Claude investigation/plan must finish before
   an implementation Dispatch is eligible.
3. Create an Orca Task with a self-contained spec via `orchestration task-create
   --spec ... --run ... --retry-request ...`. Record its receipt. The spec contains
   target, change, constraints, ownership and observable acceptance. It explicitly
   instructs loading the pinned task/plan/context and returning the versioned result.
4. `worker-start --task ORCA_TASK --run RUN --worktree EXACT --agent VERIFIED_CLIENT
   --retry-request REQUEST --json` starts the authoritative attempt. The DeepSeek
   adapter can use any verified coding client. Do not assume a model flag is
   supported for that client; honor the installed help and client configuration.
5. Persist returned Dispatch and request IDs with `orca-receipt`. Failed or unknown
   launch receipts include residual resources and exact recovery actions; preserve
   them. `worker_command` builds argv only after live runner validation; it never
   executes the command and never wraps shell commands from issue text.
6. Check the coordinator mailbox for worker_done/escalation/question. Verify the
   authoritative Dispatch and output, process every message, then ack the delivery.
   Workers obey the live preamble for heartbeat, follow-up checks and exactly one
   `worker_done --outcome succeeded|failed`. Worker settlement is not acceptance.
7. After a valid settlement, release/reuse the proven terminal per Orca docs.
   Run `open-pr` so CodeRabbit can review, then transfer to a separate verification
   checkout with the **exact output SHA**. Preserve the editing workspace. Antigravity
   judges the actual diff with the manager's check results as data (see
   [Independent verification](#independent-verification)); record its verdict with
   `verify`. Send failed criteria as actionable corrections.
8. Rework follows the manager's two-attempt cap. For an Orca *failed/stopped* Task,
   use documented `--task` and `--retry-of`; a successful implementation Dispatch
   followed by semantic verification failure needs a separate dependent rework Task
   under the same manager task/attempt counter. Never misuse `--retry-of` on a
   succeeded Dispatch. Record both Task IDs. The Codex App's approval and merge
   (`codex-merge`) and final Claude confirmation follow.

### Independent verification

Antigravity (`agy`, Google's Gemini models) is the independent verifier for tasks and
governance PRs since 2026-12-06; Codex held the role before. The `d3hl-codex` GitHub
App, the `codex-verification` check and `codex-merge` keep their names: the App still
checks, approves and merges, and does not depend on a Codex subscription.

1. Make a clean verification checkout at the exact commit, outside the temp
   directory (the guard blocks edits under it, and the wrapper refuses it).
2. Run the registered checks with the manager: `inspect-checkout TASK CHECKOUT COMMIT`
   or `review-inspect KEY CHECKOUT`. They run the exact registry argv at that commit
   and return the diff and check results. The diff is read first; then each check runs
   in its own throwaway clone inside a rootless `bwrap` sandbox with no coordinator
   credentials, manager state, agent sockets or LAN, and network only through an
   allowlist proxy for package registries (D3S-154,
   [verification sandbox](../knowledge/verification-sandbox.md)). Each check's
   evidence starts with the isolation that was in force. Passing `unittest -v` results
   are left out and counted on an `omitted:` line; all other output is as printed
   (D3S-319). `Check sandbox unavailable`
   stops verification: escalate it and never run the checks another way.
3. For a task, after `open-pr`, wait up to 20 minutes for CodeRabbit on the exact
   head. Stop waiting at the first of: a review whose `commit_id` equals the head
   (`gh api repos/<repo>/pulls/<n>/reviews`); a CodeRabbit "Review failed" or
   "Review skipped" notice on the PR (`gh api repos/<repo>/issues/<n>/comments`);
   20 minutes. With a review, take its unresolved inline comments. Otherwise write
   `none` and say why in HANDOFF. Each new head during rework gets its own wait.
   CodeRabbit is advisory: the wait never blocks the task beyond the limit
   (D3S-181: 14 measured reviews took 2-16.4 minutes, median about 8.5).
   Governance PRs use whatever CodeRabbit has posted on the head.
4. Fill in [the verifier prompt](verifier-prompt.md) under the temp directory and run
   `python3 -m contract_master antigravity-verify CHECKOUT PROMPT SCHEMA OUTPUT`.
   It finds the D-Bus on which agy's keyring sign-in is reachable (the address
   changes when Orca serve restarts) with the quota-free `agy models` probe, runs
   `agy --sandbox` with a fixed model, and writes only the structured verdict.
   agy 1.5.31 in headless mode denies tools it cannot prompt for (D3S-242), so the
   wrapper gives it one session-only permission, `read_file(<checkout>)`. A run
   that reports denied tools fails with `Antigravity denied tools: ...`, and after
   the run the checkout must still be clean or the verdict is refused.
5. Outcome `verdict`: submit OUTPUT with `verify` (or `review-verify`). A "not signed
   in" error: escalate to the owner, who signs in with `agy` in an Orca terminal; never
   start a browser sign-in inside a turn. Outcome `deferred` (five-hour quota below
   10%, or a quota error): go to step 6.
6. Codex fallback. Run `codex-verify` only after `antigravity-verify` returned
   `deferred` in the same turn, never for any other Antigravity failure:
   `python3 -m contract_master codex-verify CHECKOUT PROMPT SCHEMA OUTPUT`, with the
   same checkout and schema and the prompt filled with verifier `Codex` and author
   `codex`. It runs Codex with a fixed model (`gpt-6-luna`, high effort) in a
   read-only sandbox, stdin closed, and writes OUTPUT only when the structured result
   passes the real contract with `author: codex`.
   - `verdict`: submit OUTPUT with `verify` (or `review-verify`) and note in HANDOFF
     that Codex verified because Antigravity deferred. It counts like any verdict: the
     two-attempt cap, escalation and the moved-head reset are unchanged.
   - `deferred` (a Codex usage-limit, quota or rate-limit error): record HANDOFF and
     leave the task or record in verification for the next turn. Like an Antigravity
     deferral, it is not a verdict, not an attempt and not an escalation.
   - Any other error raises: stop and report it, as for an Antigravity failure.

   Antigravity is tried first again on every turn; Codex is never the first choice.
   **Not active yet:** the coordinator skips this step, and treats an Antigravity
   `deferred` as before, until a supervised proof in
   `docs/operations/runner-verification.md` passes. The first proof (2026-12-12) failed.

7. Remove each verification checkout once you have finished with it, with or without
   a verdict, one command for each: `rm -rf /full/path/to/checkout`. Write the path
   out in full, with no variables, loops or globs: Claude Code stops `rm -rf "$D/$x"`
   with a permission prompt, which fails an unattended run (D3S-286).

After a passing verdict, `codex-merge` and `review-merge --live` run one shared routine
(`contract_master/merging.py`): post `codex-verification`, approve the exact head,
then merge with that `sha`. GitHub can refuse a merge for a few seconds after the
check is posted (405 "Required status check ... is expected", D3S-166/167), so the
routine reads the PR again and waits up to 60 s for it to settle. A failed required
check (required by the base branch's rulesets or protection) or an unmergeable PR
still stops for escalation; an optional failure does not. A required check bound to an
App fails only by that App's check run; the same name failed by another App or by a
commit status waits (D3S-300). A `stale` check run counts as failed. Checks still pending after
60 s return `{"waiting": true, "reason": ...}`: not an escalation; record it in
HANDOFF and rerun the merge next turn. A rerun skips the check and approval GitHub
already has.

Never run `agy` or `codex exec` directly in a turn: the guard refuses both and allows
only the two wrappers. Never use `--dangerously-skip-permissions` or Codex's bypass flag.
One XHigh verification costs about 2-3% of the weekly Gemini quota; Sweepie and PR
desk run on Antigravity too and share it (`agy usage` shows both limits). The Codex
fallback shares the Codex quota with the automations still on Codex, and works only
while the Codex subscription stays.

### DeepSeek workers on the paired `alma-worker` server

Since 2026-12-06 the configured runner sets `"environment": "alma-worker"`: its workers
run on the Orca server of the AlmaLinux worker VM, as the unprivileged Linux user
`worker` ([worker host](worker-host.md)). The VM is built by pve-orchenv's
`worker_host` role and holds no personal credentials. The coordinator on ntnsg-rh3
reaches the server through the `alma-worker-tunnel` user unit (RH3 `127.0.0.1:6793` to
the VM's `127.0.0.1:6792`, as the forward-only `courier` account). It copies pinned
context in to `/srv/orca-context` and collects output commits by full SHA, both as
`courier` (exact commands in the worker host doc). The previous host `rh1-d3` was
retired on 2026-12-16.

**Route (Orca 1.4.274 and later): place the worker with `--on <environment>`.** The Run,
Task and mailbox stay on the coordinator's own Orca; only the worker lives on the server,
and it is addressed by Dispatch id, never by a terminal handle. Installed 1.4.274 refuses
`worker-start --environment <server>` before launch with `agent_server_route_refused`
(first seen on D3S-136, 2026-11-26) and suggests `--on`. Orca 1.4.243 had the opposite
rule (`--on` refused with `server_required`), so re-read the installed placement guide
after every upgrade (`skills get orchestration --reference references/placement-and-remote.md`).
`--worktree current` is not valid with `--on`.

Use the runner's configured `environment` below. If its config names an
`instabox_box`, connect to the box before step 1: run `instabox wake <box>` with the box
name from that config, then start the tunnel with
`systemctl --user restart instabox-worker-tunnel` (`worker_command`'s `wake_argv` and
`connect_argv`). An idle box pauses and drops its pairing. Wait until
`project setups --environment <environment> --json` answers before reading the project
row. For the Instabox runner, use `instabox-worker` as the environment.
Connect the same way before every later read, check or result fetch on that server.
The tunnel runs only on demand, because starting it requests an SSH certificate, which
wakes a paused box: keep it up while a dispatch is active on the box (the worker reports
back over the pairing), and stop it with `systemctl --user stop instabox-worker-tunnel`
(`release_argv`) once the result is fetched and no dispatch is active, so the box can pause.

1. Read the server's own project row: `project setups --environment <environment> --json`.
   Take `repoId` from the row whose path is the target's clone under
   `/var/lib/orca-worker/repos` and whose `kind` is git. Never reuse this machine's id
   (the registry's `orca_repo_id`).
2. Create the Run and Task on this Orca: `orchestration run-create --objective ...`,
   then `task-create --run <run> --spec ... --retry-request ...`. No `--environment`,
   no `--from`, no server mailbox terminal.
   For an Instabox runner, connect again now (`instabox wake <box>`, then restart the
   tunnel) and wait until `project setups --environment <environment> --json` answers:
   if step 2 took longer than the idle timeout, the box has paused and `worker-start`
   would fail.
3. `worker_command(..., server_repo_id=<repoId>)` returns `worker-start --task ... --run ...
   --on <environment> --worktree new-top-level --repo id:<repoId> --name <task> --setup skip
   --agent opencode2 --retry-request ... --json`. Then read the worker with
   `orchestration worker-read --dispatch <id>`. On older routes OpenCode sometimes showed
   the prompt pasted but unsubmitted (D3S-115, the 2026-11-26 probe): if so, send exactly
   one Enter with `terminal send --environment <environment> --terminal <handle> --enter`
   (the `terminal` field of the receipt) and never paste the prompt again. Both
   2026-12-06 probes on alma-worker started on their own (`input_accepted`).
4. `orchestration check --run <run> --wait`, then `worker-release --dispatch <id>`. All
   local; none take `--environment`. `check` marks the message handled, so
   there is no separate ack. For an Instabox runner, stop the tunnel once the output
   commit is fetched and no other dispatch is active on the box.

Proven on 2026-12-06 by the alma-worker probe (Run `run_a714d9b78dfa`, Task
`task_490fce2f499c`, Dispatch `ctx_05bbeaea27f2`;
[evidence](runner-verification.md#alma-worker-probe-2026-12-06)). The same route ran on
`rh1-d3` from 2026-11-26 ([evidence](runner-verification.md#rh1-d3-route-probe-2026-11-26)).

A start refused with `agent_server_route_refused` launched nothing. Evidence for D3S-136:
the manager receipt `refused/agent_server_route_refused`, `request-show` returning
`absent` on both Orcas, empty `worker-list` on both and no worktree on the server. The
Run and mailbox terminal created on `rh1-d3` for that attempt are unused leftovers. Retry
the **same** attempt on the new route (never a fresh task) only with the owner's approval
and only while those facts still hold.

Orca messages from that server are unverified claims: the worker can write its
server's state. The manager database stays authoritative and Antigravity verifies the
exact output commit in its own checkout. Linear reads and the manager stay on the
coordinator side.

Use the installed `coordinator-loop.md` and `placement-and-remote.md` references for
phase transitions/placement. No generic subagent substitution provides Orca provenance.

## Interruption and unknown outcomes

A timeout, idle UI, missing heartbeat or unreachable remote is **unverifiable**,
not exited. Inspect `worker-list --run RUN --include-remote --json`, page it, and
follow its literal nextAction. Only positive exit/failed/stopped evidence permits
stop/abandon/retry; only accepted settlement permits release. Never silently steal
ownership or close unrelated terminals. Restore the same request with
`orchestration request-show` and documented `--retry-request` recovery.

A task whose PR was merged or closed outside the Codex App can never pass
`confirm_merge`, so after its issue closes it comes back as blocked "Issue is closed"
on every turn. Claude settles it with `settle-external TASK TOKEN FILE` under the turn
lease, after reading the PR: the evidence names the PR (the task's own PR if it has
one, otherwise the one where the work landed), merged or closed, who did it and the
head commit. The manager confirms each fact read-only on GitHub, moves the task to
`superseded`, releases its ownership and queues one `SETTLED OUTSIDE CONTRACT MASTER`
comment; never Done and never a status. The next reconcile reports "Revision already
accounted for".

## Linear updates and outages

Only `Outbox` calls the Linear workflow transport. Queue items have deterministic
keys; comments carry stable hidden markers. Writes are ordered globally by sequence.
`flush-one` commits `sending` before I/O. Concurrent flushers can observe delivery
but cannot send that entry again. Confirmed pre-send outages restore pending.
Accepted writes with lost acknowledgments reconcile by comment marker/current
state. No readback proof leaves the item uncertain and blocks later workflow writes.

A `draft_issue` entry creates the follow-up issue `draft-followup` drafted, with the
labels from its payload (always including `needs-approval`; a payload without that label
is refused before any write), then relates it to the escalated issue with a `related`
relation. Idempotency is by the outbox key digest: the description carries it as a
visible `Contract Master outbox key:` line and the hidden marker, and a retry finds the
issue by listing the payload project. If the lease is lost before the relation write,
nothing is written: the reset to pending fails the same lease check, so the entry stays
`sending` and the flush returns a not-sent recovery receipt. After `recover-not-sent`
under a valid lease ([Recovery](coordinator-phases.md#recovery)), the retry finds the
issue by its marker and adds only the relation. An entry refused because two issues
carry its key digest stays `sending` with a `RefusedBeforeWrite` receipt and no write;
one remaining issue without the relation keeps the entry uncertain, until an operator
adds the `related` relation by hand and flushes again. Only a flush that finds no issue
with the digest returns a not-sent recovery receipt, and after `recover-not-sent` the
next flush creates the issue once. A failed or
unconfirmed relation write keeps the entry uncertain with the provider's error
receipt, as does an interrupted entry whose issue exists without the relation: the
next flush delivers it once the relation is visible; otherwise an operator follows
the receipt's `writeId`/`nextSteps` or adds the `related` relation by hand, then
flushes again. A lone matching issue sent by a flush is adopted or delivered only when
its title equals the draft's and its description has the exact
`Contract Master outbox key:` line; otherwise nothing is written and the entry stays
uncertain with a `RefusedBeforeWrite` receipt naming the issue, until an operator
follows the receipt check below. An entry already `sending` from an interrupted send
whose lookup finds such a mismatched issue keeps its existing receipt and stays
uncertain. A listing whose description cannot be read is a provider fault: the flush
writes nothing and no not-sent receipt is issued.

Before acting on a mismatched issue, an operator reads the entry's saved receipt first:

- A `RefusedBeforeWrite` receipt (`{send_id, error, type: "RefusedBeforeWrite"}`): the
  operator either restores the issue's title and exact `Contract Master outbox key:`
  line, adds the `related` relation and flushes again, or deletes the issue. After a
  delete, the next flush returns the not-sent receipt and, after `recover-not-sent`,
  creates the issue once.
- Any receipt other than `RefusedBeforeWrite`, such as a plain `{send_id}` receipt (an
  interrupted send) or the provider's error receipt (a failed or unconfirmed relation
  write): the operator never deletes the issue. They restore the title and exact
  `Contract Master outbox key:` line, add the `related` relation and flush again, or
  escalate.
- After restoring a follow-up issue, the operator checks its current task (the active
  row, else the newest) with `tasks --issue <follow-up>` and `show <task>`, not its
  Linear status (a person can set Done by hand, and a Done update can still wait in the
  outbox), and checks again after the next reconciliation. No task yet (for example, the
  issue still carries `needs-approval`): check again after it is approved and
  reconciled. An active task is linked at the next reconciliation once the entry is
  delivered. A task whose `phase` is `done` but has no `followup_of` finished without
  the link, so the automatic close never ran: the operator escalates it to a person, who
  checks that the follow-up's merge carries the escalated work and closes the escalated
  issue and its PR by hand. A linked task's `followup_closure` decides as usual, and any
  other phase stays with a person. The operator never closes escalated work by hand on
  their own.

Orca `linear_write_unconfirmed` receipts are preserved as typed error text. Follow
the returned exact writeId/nextSteps for a bounded replay, or inspect complete
readback first. Never blind-resend a comment or generate a new key. If no positive
delivery proof is possible, keep uncertain and escalate; an operator must resolve
that specific row based on the provider receipt, not reset the whole queue.

A lease rejection after an outbox reservation but before any send returns a
structured `recovery` receipt in the CLI error. Save the unchanged recovery object
on the Linux coordinator host as
`/tmp/contract-master-outbox-recovery-<uid>/<send_id>.json` in a coordinator-owned
0700 directory, with file mode 0600. The coordinator guard allows temporary files;
this artifact grants no manager authority. Keep the original error in the recorded
Orca turn output, and include its spool path in HANDOFF only while still leased.
Every new turn reads this spool after acquiring its lease and before flushing.
A current turn may use the exact receipt file and run
`recover-not-sent <file> --lease <lease>`, then flush normally. Only the trusted
coordinator's `SendNotAttempted` exception supplies this proof; never construct it
from a timeout, an outbox row or a worker claim. Recovery matches the exact send
reservation, so an old receipt cannot reset a later attempt. Ambiguous sends still
require provider readback and are never reset by this command.
Archive the spool receipt only after confirmed recovery. If reboot cleared the
spool, recover only the exact receipt from the prior Orca turn's recorded CLI error;
if that evidence is unavailable, keep the uncertain row and escalate.

HANDOFF is stored in SQLite before export and enqueue. `export-handoffs` recreates
`.state/handoffs/*.json` after an interrupted export. The outbox survives process
restart, preserves order and reconciles delivery without duplicate updates.
Coordinator turns keep no local turn log: `.state/coordinator-turn-HANDOFF.md`
(1 MB, read by no prompt or person) was retired on 2026-12-07 (D3S-176) and moved to
`.state/archive/coordinator-turn-HANDOFF-2026-12-07.md` on ntnsg-rh3.

Installed Orca 1.4.235 rejected raw issue UUIDs with `linear issue` (even with
`--id`). That limitation is fixed in installed **1.4.240**, whose help accepts a
Linear key, raw issue ID or URL for both the positional argument and `--id`. Use
provider identifiers such as D3S-99 in human-facing text, and preserve UUIDs for
durable task/dependency identity. Intake uses listing and relation identifiers,
and outbox entries carry provider identifiers.
