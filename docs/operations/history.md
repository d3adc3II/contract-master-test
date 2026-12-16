# Operations history

Dated history moved out of [HANDOFF](HANDOFF.md) and the [pilot gates](pilot.md) on
2026-12-07 (D3S-176), unchanged apart from the headings. It is a record, not
instructions: where it disagrees with the current documents, they win. It is not
pinned context and not on the startup reading list.

## HANDOFF log (to 2026-12-06)

- Issue: [D3S-101](https://linear.app/d3space/issue/D3S-101), parent D3S-98.
- Phase: inspection and verification complete; In Review. No Done transition.
- Owner: human reviews evidence and remediation scope; Codex confirms resulting gates.
- Workspace: manager `main` at `e5d69e4` (PR #8 runner probe, PR #9 D3S-99 review
  and PR #11 manager fixes merged); the documentation/config changes are committed.
- Runner: OpenCode 2.1.4 / Orca `opencode2`, actual OpenRouter
  `deepseek/deepseek-v4.1-flash-1017`. Probe commit
  `f381bb8126a25ba0e7c90420372ed7ea8afbd101` from `d3adc3II/deepseek-runner-probe`
  is now on `main` via PR #8 (`aa1976a`); only its fixture module changed.
  Independent 7 fixture + 38 repository tests and portable result/read proof passed.
  [Runner evidence](runner-verification.md). The worker was released and delivery acked.
- Audit: [gate PASSES as of 2026-10-29](linear-status-audit.md). The admin set
  every D3S PR event (including merge) to No action and disabled parent auto-close
  and stale cancellation; `merge_gate_audited=true`. The 2026-10-25 inspection
  captures remain under `.state/linear-audit/`.
- Auto-archive closed items: 6 months. No branch overrides.
- Integration checks: commit linking off; GitHub issue sync has no repositories;
  GitLab not enabled; Loops unavailable on the current plan (paid-plan gate shown).
- Access correction: direct Orca browser access worked despite the runtime's
  `browser_unavailable` diagnostic. Actual settings replaced the earlier access
  blocker. User-supplied rule values are no longer required for this inspection.
- 2026-11-03 (evening): automation `c0e63d16-…` on ntnsg-rh3 is enabled, hourly
  (`*/60`), fresh session per run (a reused session made the 10:00 SGT run fail with
  "Orca stopped watching this run"). RH1 runs no Orca app and stores no trace of
  `dc0657b8-…` for user `d3`, so only one schedule exists. If Orca is opened on RH1,
  list automations there and disable `dc0657b8-…` if it reappears.
- 2026-11-03 (later): coordinator moved to `ntnsg-rh3` (manager database byte-identical,
  automation `c0e63d16-…`, created disabled). Worker server `d3-worker-orca` on RH1 runs
  sandboxed as `d3` on 127.0.0.1:6792, tunnelled from RH3 and paired as `rh1-d3`; probe
  Dispatch `ctx_a001868bdc78` passed; runner re-enabled. Gate 3 done again. `cm-worker`
  is still running on 6791 as a fallback.
- 2026-11-03: worker host changed to Linux user `d3` on NTNSG-RH1, Orca environment
  `rh1-d3` ([worker host](worker-host.md)). Runner set `enabled: false`; gate 3 is
  reopened until coordinator credentials are removed from `d3` on NTNSG-RH1 and a
  probe on `rh1-d3` passes. The `cm-worker` notes below are history.
- Runner isolation (gate 3) done 2026-10-29: DeepSeek workers run as Linux user
  `cm-worker` on a localhost-only Orca server (environment `cm-worker`,
  [worker host](worker-host.md)); probe Dispatch `ctx_ac7cba883d03` confirmed model
  `deepseek/deepseek-v4.1-flash-1017` and blocked access to coordinator credentials.
- Gate 4 rechecked 2026-10-29 on Orca 1.4.243: listing, cursor paging and full-read
  completeness pass (6 issues, read-only). Relation direction not re-observed: no
  live blocking relation exists in D3S; unknown shapes fail closed.
- Coordinator flow: runner `environment: cm-worker`; `worker_command` adds
  `--environment cm-worker --from <mailbox>`; coordinator prompt and Orca doc use
  that flow instead of `--on`. (The `environment` line was lost when #25 was merged
  after #24 and is restored here.)
- Gate 7 (2026-10-29): reviewed master `b590eb4` pinned (bundle `84ca586b…80fad8`),
  `automation_enabled=true`; the former delivery-only automation `dc0657b8-…` is now
  the single coordinator schedule (agent `claude`, every 10 minutes, precheck: clean
  `main` and no `doctor` blockers). Intake no longer comments on settled issues.
- Configuration: production runner `enabled=true`, automation enabled.
  Reviewed master `26e14a8` pinned (bundle digest `9ac1eae1…c5b7eb`). No external rule,
  credential, historical issue or deployment was changed. PRs #8 and #9 were
  merged on GitHub by account `d3adc3ii`; that is not recorded human-review evidence.
- Code changes merged via PR #11 (`e5d69e4`, outside D3S-101) by `d3adc3II` with
  no recorded GitHub approval; CI passed on Python 3.9 and 3.13. Rework can no longer skip dispatch via `observe-head`; provider
  read failures no longer post triage comments or fence tasks; phase rules live in
  `contract_master/phases.py`; schema validation rejects unsupported keywords and
  is cross-checked with `jsonschema` in CI. 57 tests pass.
- Role change (planned in PR #13, `45b78f3`): Claude plans and decides completion,
  Codex verifies, reviews and merges, humans handle escalations. The v1 `plan`,
  `task` and `completion` schemas were edited in place (`author: claude`;
  `reviewer`/`merger` replace `human_reviewer`/`human_merger`) because nothing is
  live. The merge gate now needs a registered Codex `merge_identity`, which is
  `null` until the pilot creates that GitHub identity. 63 tests pass.
- Codex merge automation (plan PR #20): `open-pr` and `codex-merge` manager commands,
  `contract_master/github_app.py` (App tokens from 1Password, narrowed per step) and
  the `github_apps` registry block. Dry run by default; `--live` stays gated. The
  live test passed 2026-10-29 in `d3hl/sandbox` PR #1: opened by `d3hl-orca[bot]`,
  checked, approved and merged by `d3hl-codex[bot]`; rerun made no duplicate writes.
  Registry now records both Apps; their keys are in the dedicated 1Password vault
  `contract-master`, the only vault the service account can read; a second live
  run with those keys (`d3hl/sandbox` PR #2) also passed. `contract-master` stays on
  phase A branch protection; phase B applies to onboarded target repos. 83 tests pass.
- Gate 8 **passed** (2026-10-30). [D3S-114](https://linear.app/d3space/issue/D3S-114)
  is Done (2026-10-29): planned, implemented by DeepSeek (`cd7486f`, Dispatch
  `ctx_56bf0be2af03`), PR #29 opened by `d3hl-orca[bot]`, verified, approved and
  merged by `d3hl-codex[bot]` as `a6bccb7`, confirmed by Claude. Scenarios 01 and 05
  observed live. [D3S-115](https://linear.app/d3space/issue/D3S-115) is Done
  (2026-10-30, manual run 132): DeepSeek `f5540e6` (Dispatch `ctx_1e04d27edf3a`),
  Codex pass, PR #32 merged by `d3hl-codex[bot]` as `9b3e141`, Claude reran the
  checks on the merged commit. All ten scenarios are recorded in
  [failure-scenarios.md](../knowledge/failure-scenarios.md).
- D3S-115 was closed by hand at 18:05 UTC on 2026-10-29 without a manager task, then
  reopened. Intake meanwhile queued `TRIAGE: Issue is closed` for it; the owner chose
  to send it in order. Fixed: intake no longer comments on closed issues.
- Dispatch quirks (documented in the coordinator prompt and Orca doc): `worker-start`
  left the OpenCode prompt pasted but unsubmitted (send exactly one Enter); `codex
  exec` needs stdin closed (`< /dev/null`).
- Overlapping runs: Orca started run 106 while 105 was still active, and scheduled
  runs 133 and 134 alongside manual run 132 (Orca marks manual runs `completed`
  while they work). Fixed: every turn holds the manager's turn lease and the
  precheck ends with `turn-check`.
- Coordinator outage (2026-10-29 22:10 to 2026-10-30 01:50 SGT, runs 109–131): the
  automation's agent had been switched from `claude` to Codex. Inside Codex's
  sandbox the Orca runtime was unreachable (`runtime_open_failed`), so every turn
  stopped before intake. No provider writes; outbox all delivered. Per-turn notes
  are in the local `.state/coordinator-turn-HANDOFF.md`. The owner set the agent
  back to `claude` and re-enabled it (2026-10-30).
- Ownership rows for D3S-114 and D3S-115 still exist in the manager database
  (both tasks done). They are preserved; reconcile before any cleanup.
- Turn lease is live: the automation precheck ends with `turn-check` (2026-10-30).
- D3S-113 closed as Done by hand (delivered by PR #21). D3S-109 (onboard
  `d3-corp/cf-mcp-gw` and `d3-corp/action1-dashboard`) is done in reviewed PRs,
  not by the coordinator. Step 1, label routing, merged (#35). Step 2: Apps
  installed on `d3-corp` (installations 176676496 orca, 176676979 codex; both reach
  both repos), Linear projects Cloudflare MCP Gateway and Action1 Dashboard, repos
  made public and on phase A protection, worker clones and Orca repos registered,
  checks verified on `main`, target `AGENTS.md` PRs (cf-mcp-gw #6,
  action1-dashboard #1), registry entries in this change.
- D3S-109 step 2 complete: target `AGENTS.md` PRs (cf-mcp-gw #6, action1-dashboard
  #1) and registry change #36 merged. DeepSeek runner probes passed on both
  repositories (2026-10-30, [runner verification](runner-verification.md)).
- D3S-109 step 3 complete (2026-10-30, one coordinator turn): first docs pilot per
  repository, both Done. [D3S-116](https://linear.app/d3space/issue/D3S-116)
  (cf-mcp-gw README and onboarding note): DeepSeek `d860e29` (Dispatch
  `ctx_e480b8dbba58`), Codex pass, PR #7 opened by `d3hl-orca[bot]` and merged by
  `d3hl-codex[bot]` as `91806ff`. [D3S-117](https://linear.app/d3space/issue/D3S-117)
  (action1-dashboard README section): DeepSeek `7e6c229` (Dispatch
  `ctx_ec8d7f6f02f8`), Codex pass, PR #2 merged by `d3hl-codex[bot]` as `d6abcc5`.
  Claude found each merged tree identical to the verified commit and reran the
  registered checks on it. One attempt each, no rework.
- Phase B protection applied to `main` of both repositories at the owner's request
  (2026-10-30): required `codex-verification` from App 5511451, push only
  `d3hl-codex`, `enforce_admins` on; PR still required (0 approvals, since
  `codex-merge` checks the Codex approval). Phase A settings are saved under
  `.state/branch-protection/` for rollback.
- Observed in D3S-117: the worker's first `worker_done` used a mistyped task ID and
  Orca rejected it; its resend settled the Dispatch. The worker's
  `~cm-worker/repos/contract-master` checkout was stale (`c92b334`, registry without
  `b590eb4`), so `bundle` refused there; it used an existing bundle whose digest
  matched. Neither prompt needed the extra Enter. That checkout was fast-forwarded
  to `87af868` on 2026-10-30.
- D3S-109 closed as Done (2026-10-30, owner decision): every step and acceptance
  criterion was met, so no child issues were needed.
- 2026-11-01: Governance PR review path implemented by DeepSeek on `cm-worker`
  (`contract_master/governance.py`, `review-*` commands, `pr_reviews`, two schemas,
  the enabled `governance_review` block and tests/docs); verification pending. PR
  #56 is unchanged.
- 2026-11-01: `d3-corp/corp-integrated-dashboard` onboarding started (no Linear
  issue; tracked in project Corp Integrated Dashboard `90d27bb0-…`, label
  `repo:corp-integrated-dashboard`). The repo held a real Action1 tenant snapshot
  while briefly public; `src/data/raw.ts` was replaced with fictional Contoso data
  and history rewritten (`a2e27c1` → `d6f76be`). GitHub may still serve the old
  SHAs until Support purges them. Then: public again, phase A protection (saved in
  `.state/branch-protection/`), both Apps mint narrowed tokens for it,
  `typecheck`/`build` pass on `d6f76be`, worker clone
  `~cm-worker/repos/corp-integrated-dashboard` (`57907de9-…`), target `AGENTS.md`
  PR (corp-integrated-dashboard #1), registry entry in this change.
- 2026-11-07: `d3hl/pve-orchenv` onboarding started (no Linear issue; tracked in
  project PVE Orchestration Env `15fd150b-…`, label `repo:pve-orchenv`). Python 3.12
  installed on RH1 (RH3 already had it). Checks `test` and `lint` pass on `5cad6fe` on
  both hosts and leave the checkout clean. Worker clone `~/worker/repos/pve-orchenv`
  (`d2492923-…`), target `AGENTS.md` PR (pve-orchenv #1), registry entry in this
  change. Blocker: the `d3hl` installations of both Apps (176325322, 176202750) do not
  include pve-orchenv yet (narrowed token mint returns 422); the owner added it to
  both the same day and narrowed tokens now mint for both. DeepSeek runner probe passed
  (Dispatch `ctx_ad25fd4ff9ae`, [runner verification](runner-verification.md)). Next:
  merge pve-orchenv #1 and this change, one bounded docs pilot issue, then phase B
  after its first `codex-merge`. The owner's `feat/pve-bare-metal-provisioning`
  work is unaffected until phase B, which stops direct pushes to `main`.
- 2026-11-26: Orca 1.4.274 refuses `worker-start --environment rh1-d3`
  (`agent_server_route_refused`) and places remote workers with `--on rh1-d3`; the Run and
  mailbox now stay on the coordinator's Orca. Found when automation `c0e63d16-…`, enabled
  and rescheduled by the owner (`* 12 * * *`, session reuse on), ran D3S-136 (task
  `task-543ba26c…`, attempt 1, phase implementing): the launch was refused before anything
  started (no Orca task, Dispatch or worktree; `request-show` absent on both Orcas). The
  automation was disabled again the same day. `worker_command` now builds the `--on` route
  ([Orca doc](orca.md#deepseek-workers-on-the-paired-alma-worker-server)). The probe passed the
  same day (Dispatch `ctx_b0453172b7ad`, [evidence](runner-verification.md#rh1-d3-route-probe-2026-11-26)),
  and so did the Linear recheck and a reconcile on a database copy (plan Steps 5.3-5.4).
  The owner keeps the schedule `* 12 * * *` (as cron: every minute 12:00-12:59 SGT; live
  session reuse is on). The automation stays disabled and D3S-136 parked until the owner
  decides to re-enable it and approves resuming that same attempt. Plan:
  [orca-upgrade-rh1-rh3](../plans/orca-upgrade-rh1-rh3.md).
  Resolved: D3S-136 is Done; d3-corp/action1-dashboard PR #3 was merged by
  `d3hl-codex[bot]` as `c12fce7`.
- 2026-11-29: `d3hl/subscription-tracker` onboarding (no Linear issue yet; plan
  [onboard-subscription-tracker](../plans/onboard-subscription-tracker.md)). Public repo,
  seed `10fb4a3` (approved design, plan, `AGENTS.md`), phase A protection saved in
  `.state/branch-protection/`. Orca repo `09015dd3-…` on RH3 (folder project upgraded to
  git in place) and `05a7fc9e-…` on `rh1-d3`, clone `~/worker/repos/subscription-tracker`.
  Runner probe passed (Dispatch `ctx_414fd2272d9d`,
  [evidence](runner-verification.md#subscription-tracker-probe-2026-11-29)). Linear project
  Subscription Tracker `9121318d-…` and label `repo:subscription-tracker` created; both
  `d3hl` App installations include the repo (narrowed tokens mint for both) and phase A
  lets `d3hl-codex` push. Next: merge this registry change, then the first product issue
  (plan Task 1).
- 2026-11-29: subscription-tracker's first product task D3S-139 (plan Task 1) is Done:
  DeepSeek `5b78eee` (Dispatch `ctx_d46bbdbaa624`), Codex pass, PR #1 opened by
  `d3hl-orca[bot]` and squash-merged by `d3hl-codex[bot]` as `dc2d141`; Claude reran
  `test` and `typecheck` on the merged commit. Phase B protection applied the same day at
  the owner's request. Child 2, D3S-140 (plan Task 2), is Done the same day: DeepSeek
  (Dispatch `ctx_247be405d779`), Codex pass, PR #2 merged by `d3hl-codex[bot]` as
  `6c45d45` under phase B.
- 2026-11-29: subscription-tracker v1 is complete (D3S-138 Done). Children 3-6 were each
  merged by `d3hl-codex[bot]`: D3S-141 PR #3 `578873b`, D3S-142 PR #4 `3778b04`, D3S-143
  PR #6 `096dee8`, D3S-144 PR #7 `e29a049`. The owner's `notify-send` check and service
  smoke test passed (recorded on D3S-142 and D3S-144). v2 is complete too (D3S-145 Done):
  D3S-147 PR #11 `4ca2c9e`, D3S-148 PR #12 `9d20cfd`, D3S-149 PR #13 `6aa69d0`, D3S-150
  PR #14 `b377378`, D3S-151 PR #15 `863f715`, D3S-152 PR #17 `7ddd59e`, all merged by
  `d3hl-codex[bot]`. `main` there is at `d40bbd4`
  (PR #16, Beads export).
- 2026-11-29: pve-orchenv's docs pilot D3S-146 is Done (revision 2; PR #2 squash-merged by
  `d3hl-codex[bot]` as `99f6d4e`, its first `codex-merge`). Phase B protection applied to
  its `main` the same day at the owner's request: required `codex-verification` from App
  5511451, push only `d3hl-codex` (the owner is no longer on the push list),
  `enforce_admins` on, PR required with 0 approvals. Before and after settings are saved in
  `.state/branch-protection/pve-orchenv-{before-phase-b,phase-b}-20261129.json`.
- 2026-12-01: automation `c0e63d16-…` is enabled (found so by the 2026-11-30 turn; this
  supersedes "stays disabled" in the 2026-11-26 entry). At the owner's request its trigger
  is now `0 12 * * *` (once a day, 12:00 SGT, was every minute 12:00-12:59) and it uses
  fresh sessions again; both read back from the live automation and recorded in
  `config/orca-automation.json`.
- Exact next action (2026-12-01): none queued. No active manager task, no pending outbox
  entry; the only open contract-master PR is the one carrying this entry. D3S-129 and
  D3S-146 are Done in Linear (their older escalated task records are inactive), and the
  escalated governance record `d3hl/contract-master#70` was settled when the owner merged
  that PR on 2026-11-25. Owner decision: corp-integrated-dashboard has had its first
  `codex-merge`. Its classic protection is still phase A, but ruleset 26290992 on `main`
  already requires `codex-verification`, `typecheck` and `build`, with an always-bypass for
  the owner and `d3hl-codex`; phase B would remove the owner's way around it. Other work
  arrives as ordinary issues in the registered repositories' Linear projects; widening
  scope is a reviewed registry change.
- 2026-12-06: D3S-160 cutover from `rh1-d3` to `alma-worker` (plan
  [cutover-alma-worker](../plans/cutover-alma-worker.md), [worker host](worker-host.md)).
  Automation `c0e63d16-…` paused for it. Drain: every Orca dispatch settled; no manager
  task implementing or in rework (the only active records, D3S-166 `awaiting_review` and
  D3S-169 `planning`, belong to closed issues and are blocked "Issue is closed"). RH1-only
  commits (two probes, the superseded D3S-149 attempt) bundled. Backups: RH3
  `~/backups/d3s-160-2026-12-06/`, RH1 `~/backups/rh1-worker-d3s160-2026-12-06.tgz`.
  Probe Dispatch `ctx_05bbeaea27f2` passed
  ([evidence](runner-verification.md#alma-worker-probe-2026-12-06)); the runner now names
  `alma-worker`. New collect step: fetch output commits by full SHA as `courier`, never by
  branch name. Next: merge this PR, pull `main`, run one small task end to end on
  `alma-worker`, re-enable the automation, then stop RH1's `d3-worker-orca` and
  `rh1-d3-tunnel` and record that date here; RH1's files stay 14 days from it.
- 2026-12-06 PR #95 review follow-up: all six registered repositories now have ready
  git project setups on `alma-worker`, with verified clone paths and
  `/var/lib/orca-worker/worktrees` as the worktree base (P1, `contract-master-4dv`).
  The three new d3-corp clones are clean and owned by `worker`. P2
  (`contract-master-jec`) was reproduced with a context created under umask `077`:
  `scp -r` produced a `0700 courier:courier` digest directory and `worker` could not
  read the bundle. The revised [transfer procedure](worker-host.md#context-transfer)
  sets `courier:worker`, directory `0750` and bundle `0440`, and requires an access
  check before dispatch. Verified with the pinned `84ca586b…80fad8` bundle: worker
  read succeeds, bytes match the coordinator copy, and worker has no write access
  to the file, directory or parent. No worker was launched or automation resumed.
- 2026-12-06 post-merge pilot (D3S-160, after #95): D3S-173 ran end to end on
  `alma-worker` (Run `run_6fa92916f23c`; attempt 1 Dispatch `ctx_16b893fb58d6`, Codex
  rework on one sentence that came from the plan; attempt 2 Dispatch `ctx_6842c78eab87`,
  Codex pass) and merged as `0bac908` (#96) by `d3hl-codex[bot]`; Claude reran `unit` on
  the merged commit (196 OK) and the issue is Done.
- **RH1 stopped 2026-12-06 04:11 UTC.** `d3-worker-orca` on RH1 and the
  `rh1-d3-tunnel` user unit on RH3 are stopped and disabled (`disable --now`), after
  all 49 `rh1-d3` workers were exited and released. Unit files, RH1's `~/worker` and
  `~/.orca-serve`, and the paired environment `rh1-d3` are kept; RH3 port 6792 is now
  free. The 14-day rollback window ends **2026-12-20**: until then roll back with
  `sudo systemctl enable --now d3-worker-orca` on RH1 and `systemctl --user enable
  --now rh1-d3-tunnel` on RH3, then the remaining steps in the
  [plan](../plans/cutover-alma-worker.md). After it, and only on the owner's word, run
  plan step 5. Orca reported automation `c0e63d16-…` enabled (`0 12 * * *`) at 04:12 UTC.
- **2026-12-06: Antigravity replaces Codex as verifier** (branch
  `replace-codex-with-antigravity`, [design](../plans/replace-codex-with-antigravity.md),
  [proof](runner-verification.md#antigravity-verifier-proof-2026-12-06)). The manager
  runs the checks (`inspect-checkout`, `review-inspect`); Antigravity judges with
  `antigravity-verify`; the `d3hl-codex` App still approves and merges. Takes effect
  when the owner merges the PR. Before cancelling the Codex subscription: move or
  disable the four Orca automations still on Codex (Docs upkeep `30bb32b9`, Intake desk
  `8c4e078c` and `10891a78`, Owner briefing `1595e58f`); update the target repositories'
  own `AGENTS.md` wording. Benchmark finding filed as D3S-174 (awaiting approval).
- Local recovery: `.state/linear-audit/HANDOFF.md`, evidence manifest, settings
  screenshots and manager outbox preserve the result through Linear outages.

## After 2026-12-06

- **2026-12-16: RH1 retired** on the owner's word, four days before the rollback window
  ended (plan step 5 of [cutover-alma-worker](../plans/cutover-alma-worker.md)). Removed
  environment `rh1-d3`, the `rh1-d3-tunnel` unit, the `rh1-worker` SSH alias and key on
  RH3; `d3-worker-orca` and its drop-in, `~/worker`, `~/.orca-serve` and both backup
  tarballs on RH1; and the RH3 key from RH1's `authorized_keys` (login now refused).
  Two server trees under `~/.orca-serve` were root-owned from an earlier upgrade and
  needed `sudo rm`. The owner's own `orca-serve.service` on RH1 stays. Open: the owner
  revokes the worker's OpenRouter key and closes D3S-153.

## Pilot gate evidence (to 2026-12-06)

1. Human reviews/merges the bootstrap. Record the reviewed master SHA, create a
   context bundle with `bundle SHA`, verify its digest and required documents.
   **Done 2026-10-29:** pinned `26e14a8c21f1046abdecdc9bde1bd68b5a3e7259` (PR #21,
   reviewed and merged by the owner). Bundle digest
   `9ac1eae1c4e0b8fa89ac5788ecf554812ab9db11aada0524f2cb295b49c5b7eb`: recomputed
   digest, source commit and the five required documents match `git show` at that
   commit; file mode 0444. The bundle lives under the ignored `.state/context/`;
   rebuild it on another host with `bundle <SHA>` and compare the digest.
2. Verify the configured target base and approved context. The bootstrap now exists
   at commit `32e4e4630b237cb1a9c442355940bba1eb6a2dae` on `main`/`origin/main`;
   its presence does not establish human review approval. No executable issue may
   use a placeholder SHA.
3. The OpenCode 2.1.4 capability probe passed. Before production, apply the verified
   target-workspace model configuration, verify actual session model identity,
   configure runner isolation and approved `op://` references.
   **Done 2026-10-29:** workers run as Linux user `cm-worker` on a localhost-only
   Orca server ([worker host](worker-host.md)). An isolated probe (Dispatch
   `ctx_ac7cba883d03`) confirmed from session metadata OpenRouter
   `deepseek/deepseek-v4.1-flash-1017`, found every coordinator credential path
   blocked, and committed `7acb8fb` (checked independently). The worker's only
   credential is its own OpenRouter login; it needs no `op://` reference. The
   runner is `enabled: true`; live dispatch still requires `automation_enabled`.
   **Reopened 2026-11-03:** workers moved to Linux user `d3` on NTNSG-RH1
   (environment `rh1-d3`). The runner is `enabled: false` until `d3` on that host
   holds no coordinator credentials and a new probe confirms model identity and
   blocked credential paths ([worker host](worker-host.md) preconditions).
   **Done again 2026-11-03:** the `d3` worker server runs in a systemd sandbox (only
   `~/.orca-serve` and `~/worker` visible, no sudo, no docker socket). Probe Dispatch
   `ctx_a001868bdc78` confirmed the model and the hidden credential paths
   ([evidence](runner-verification.md#rh1-d3-probe-2026-11-03)). Runner `enabled: true`.
   **Moved 2026-12-06 (D3S-160):** workers run as user `worker` on the AlmaLinux worker
   VM, environment `alma-worker`, which holds no personal credentials. Probe Dispatch
   `ctx_05bbeaea27f2` confirmed OpenRouter DeepSeek from the VM's own session records and
   the confinement ([evidence](runner-verification.md#alma-worker-probe-2026-12-06)).
   `rh1-d3` stays as the rollback for 14 days ([worker host](worker-host.md)).
4. Recheck Linear context completeness and project pagination after any Orca upgrade.
   Blocking relation direction was verified live on the newly created D3S-99/100 pair
   and is covered by an adapter test.
   **Rechecked 2026-10-29 on Orca 1.4.243** (read-only, through the adapter's own
   code): the project listing returned the same 6 issues with the default limit,
   unbounded, and paged one at a time (6 pages, issued cursor advanced each time,
   `partial: false`). Full reads of all 6 passed the completeness checks (comments,
   children and relations uncapped). Completed issues that Linear auto-archives
   (for example D3S-100) appear only with `--include-archived`; this is safe because
   intake only queues open issues and reads dependencies by ID (full read of D3S-100
   passes). The D3S-99/100 relation no longer exists (Linear confirms), and none of
   the 60 most recent D3S issues has a blocking relation, so relation direction was
   not re-observed live. Unknown relation shapes fail closed; re-observe direction on
   the gate 8 issue if it has a dependency.
   **Rechecked 2026-11-26 on Orca 1.4.274** (read-only, same adapter code): 5 Linear
   projects, 29 issues. The default listing and a one-issue-per-page listing returned the
   same set in every project, each issued cursor advanced and nothing was `partial`; full
   reads of all 29 passed. A `reconcile` against a copy of the manager database produced
   44 outcomes, none `retry`, and would have queued nothing.
5. Audit Linear's GitHub/GitLab workflow automations. Disable any merge/PR rule that
   can mark participating issues Done before final Claude confirmation. Use status-neutral `Related to D3S-123`
   associations, and audit branch/title auto-linking as well as closing keywords. Record a settings screenshot
   or admin receipt and date; set `merge_gate_audited` only after verification.
6. Create a dedicated Codex GitHub identity (GitHub App or machine user) with merge
   rights on the target only; keep its credential in 1Password. Require its approval
   in branch protection, record it as `merge_identity` (`login`, `type`) in the
   registry, and confirm no other bot can merge. The adapter requires Codex approval
   on the exact head, including after new commits, and refuses if a human's latest
   review requests changes. Done: `d3hl-codex` (App 5511451, installation 176202750)
   is recorded in `merge_identity` and `github_apps.merge`.
   `d3hl-orca` (App 5516831, installation 176325322) is recorded in `github_apps.pr`.
   **Live test passed 2026-10-29** in the throwaway repo `d3hl/sandbox`
   ([PR #1](https://github.com/d3hl/sandbox/pull/1)): opened by `d3hl-orca[bot]` with
   `Related to SANDBOX-1`; `codex-verification` success from App 5511451 on
   `60941a7`; `d3hl-codex[bot]` APPROVED `60941a7`; merged by `d3hl-codex[bot]` (Bot),
   merge commit `eb980c3`; read-only gate confirmed. A second run of both commands
   made no new PR, review or check. Manager state was a temporary database; no
   Linear writes.
   Both App keys now live in the dedicated 1Password vault `contract-master`; the
   service account can read only that vault (verified 2026-10-29: one vault, two
   items). A second live run with those references passed the same day
   ([PR #2](https://github.com/d3hl/sandbox/pull/2): opened by `d3hl-orca[bot]`,
   `codex-verification` success and APPROVED on `4352260`, merged by
   `d3hl-codex[bot]` as `2cc428e`); its rerun made no new writes.
   Branch protection: `contract-master` **stays on phase A** (PR required, `unit`
   checks from GitHub Actions, push limited to `d3hl-codex` and the owner, admin
   bypass allowed). Its own PRs are opened by people or Claude, not by the manager,
   so `codex-merge` never runs on them and a required `codex-verification` would
   block every merge. Phase B (require `codex-verification` from App 5511451, push
   only `d3hl-codex`, no bypass) applies to target repositories when they are
   onboarded, after their first `codex-merge`. Applied on 2026-10-30 to
   `d3-corp/cf-mcp-gw` and `d3-corp/action1-dashboard` (D3S-109). The governance
   review path (`review-*` commands) now covers bounded registry/doc PRs; its branch
   protection stays phase A.
7. Enable only the prepared pilot registry/runner and create **one** Orca scheduled
   automation with the documented `automations create` command. Use the coordinator
   prompt, existing manager workspace and Asia/Singapore timezone. Configure 1Password
   externally; never put secret values into the automation prompt/arguments.
   **Done 2026-10-29:** pinned reviewed master `b590eb4` (bundle digest
   `84ca586bee80287de4953ea320ba084c9f3b276002ad457ea39661248380fad8`; the five
   required documents match `git show`; mode 0444) and set `automation_enabled`.
   Exactly one scheduler exists for this workspace: the earlier delivery-only
   automation `dc0657b8-…` was converted rather than adding a second. It had been
   failing every run since its agent was changed to `openclaude` (not installed);
   it now uses `claude`, `*/10 * * * *`, Asia/Singapore, the existing manager
   workspace, fresh sessions, and a prompt that only points to
   `docs/operations/coordinator-prompt.md`. Its precheck skips a run unless the
   checkout is a clean `main` and `doctor` reports no blockers. The separate
   "Daily change review" automation (Codex, read-only report) is not a manager
   scheduler. Intake now comments only on open issues; settled issues without an
   automation block are skipped without a comment.
8. Create one executable issue using the issue template and real base SHA. Observe
   all ten scenarios with simulated fault injection before widening registration.
   **Passed 2026-10-30.** [D3S-114](https://linear.app/d3space/issue/D3S-114) (base
   `35c7ff5`) is **Done** (2026-10-29): planned and Codex-verified in run 105
   (DeepSeek output `cd7486f`); after the 1Password token-file fix, run 107 opened
   PR #29 as `d3hl-orca[bot]`, `d3hl-codex[bot]` approved and merged it as `a6bccb7`,
   and Claude confirmed completion. This observed scenarios 01 (full lifecycle) and
   05 (restart recovery, run 107 resuming run 105's task) live. Overlapping runs
   were found and blocked by the precheck run lock.
   [D3S-115](https://linear.app/d3space/issue/D3S-115) records all ten scenarios at
   one commit and is **Done** (2026-10-30). Its first scheduled runs (109–131) ran on
   Codex instead of Claude and could not reach the Orca runtime. A human closed it by
   hand and then reopened it. Manual run 132 then queued it (base `a6bccb7`), planned
   it, and ran DeepSeek on `cm-worker` (Dispatch `ctx_1e04d27edf3a`, output
   `f5540e6`). Codex verified it (5/5 criteria). `d3hl-orca[bot]` opened PR #32 and
   `d3hl-codex[bot]` approved and merged it as `9b3e141`. Claude reran the checks on
   the merged commit (all ten scenarios and 86 unit tests pass) and confirmed Done.
   The result is [failure-scenarios.md](../knowledge/failure-scenarios.md): all ten
   scenarios fail safe under simulated fault injection; 01 and 05 were also observed
   live in D3S-114, the other eight are simulation only.
   Found during this gate (not yet fixed): intake queues a `TRIAGE: Issue is closed`
   comment for a closed issue that has a complete block; `worker-start` pasted the
   OpenCode prompt without submitting it (one Enter was needed); `codex exec` must
   run with stdin closed or it waits forever.

The [completion-automation audit](linear-status-audit.md) **passes** as of
2026-10-29: D3S PR events (including merge) map to No action, and parent
auto-close and stale cancellation are disabled. `merge_gate_audited=true`.
