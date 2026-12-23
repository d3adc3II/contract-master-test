# Host maintenance: Orca drift and dependency updates

Manual manager change (`docs/policies/skills.md`, "Manual manager changes").
Status: in progress (revised 2026-12-24). Part A (D3S-189), Part B (D3S-190) and Part D (D3S-188)
are done; Part C (D3S-191) is merged and rolling out: subscription-tracker since 2026-12-18,
corp-integrated-dashboard since 2026-12-21.
Part A2 was redesigned without RH1, which was retired on 2026-12-16, and reduced to a gate
around the existing OrcaUP swap on 2026-12-17. The 2026-12-19 alma-worker probe passed and
was recorded, and 1.4.314 went through the gate the same day. On 2026-12-22, 1.4.319 was swapped
in without it, by a script that matches the older 1.4.308 one. D3S-312 therefore keeps one gated
swap script in this repository and reports a version that skipped the gate. alma-worker
followed on 1.4.319 (D3S-311) and its probe was recorded on 2026-12-24. Remaining for Part A2: the
next version through that script.
Tracking issue: D3S-187.

Revision note: the first draft proposed a custom advisory bot that parsed manifests,
created `needs-approval` Linear issues and ordered cross-repository bumps as a
cascade. It was dropped after review: its precheck could never skip (a daily-summary
wake on a once-a-day schedule), the cascade had no case (no internal package exists),
and the bot needed an exception to the rule that bots never write Linear. This
version uses Ops watch for host drift and Renovate for dependency drift.

## Why

The owner wants three things kept current:

1. the Orca app version on each host,
2. the Orca skills installed on each host and in this repository,
3. the dependency versions of the registered repositories, including manifests and
   lockfiles, turned into reviewed and merged PRs.

Today Ops watch reports "Orca versions per host" once a day and stops there; skills
drift is only covered by the manual [Orca upgrade plan](orca-upgrade-rh1-rh3.md); and
dependency bumps are ad hoc.

## Goals, non-goals

- **Goal:** host and skills drift reach the owner in the existing Ops watch report.
- **Goal:** dependency drift is detected, grouped and proposed by Renovate, a
  standard tool, and merged only through contract-master's existing gates: registered
  checks at the exact head, Antigravity review, `d3hl-codex` approval and merge.
- **Goal:** an Orca app upgrade on RH3 (the OrcaUP swap, which also updates the skills)
  runs only after a gate (Part A2) has checked for live work and an upgraded, probed
  alma-worker, and has frozen the coordinator.
- **Non-goal:** a new bot, any bot writing Linear, or an LLM worker running a host
  upgrade. `workflow.md` changes only by the one ownership row in Part A2.
- **Non-goal:** cross-repository cascades. Revisit only when an internal
  `@scope/*` package is shared between registered repositories.
- **Non-goal:** DeepSeek regenerating lockfiles. Mechanical bumps are Renovate's;
  DeepSeek only takes a major bump that needs code changes, as a normal Linear task.

## Inventory (read-only, 2026-12-10)

| Repository | Dependency files | In `allowed_scope` today |
|---|---|---|
| cf-mcp-gw | `package.json`, `package-lock.json` | neither |
| action1-dashboard | `package.json`, `package-lock.json`, `pnpm-lock.yaml` (two lockfiles) | none |
| corp-integrated-dashboard | `package.json`, `package-lock.json` | both |
| subscription-tracker | `package.json`, `package-lock.json` | both |
| pve-orchenv | `requirements-dev.txt`, `versions.env`, `ansible/requirements.yml`, `bootserver/answer/pyproject.toml`, `bootserver/answer/requirements.txt` | `bootserver/answer/*` via `bootserver/answer` (narrowed in Part D); none at the root |

Orca on the coordinator host is 1.4.281. `orca skills update --all --dry-run --json`
reports pending skill updates; `skills-lock.json` pins `archify` and `archify-pr`.
Only contract-master registers a `governance_review` block.

## Design

### Part A — Orca app and skills drift (Ops watch)

- Extend the `ops` mode of [`scripts/bot_precheck.py`](../../scripts/bot_precheck.py):
  add a finding per skill that `orca skills update --all --dry-run --json` would change,
  locally, and a finding for host version skew (RH1 dropped on retirement; the
  alma-worker version finding is added by Part A2). Same state file,
  same exit codes, same tests style (injected runner, no Orca in tests).
- Ops watch's prompt adds the skills findings to the daily "Orca versions per host"
  line. Ops watch still only reports; it never starts the upgrade.

### Part A2 — gate around the OrcaUP swap (owner decision 2026-12-17)

The first design (2026-12-10, revised 2026-12-16) was a new script, `orca_upgrade.py`,
that upgraded RH3 itself, plus a 03:00 skills automation. It rested on a wrong
premise. Observed 2026-12-17:

- Orca on RH3 is the **system** service `orca-serve.service`, started from the
  root-owned `/opt/orca/orca-linux.AppImage`. Replacing it needs root; the first design
  said no sudo was needed.
- OrcaUP already upgrades RH3 with a per-version root script,
  `/opt/orca/orcaup-rh3-swap-<version>.sh`, run from a systemd transient timer: staged
  checksum, state and AppImage backup, install, readiness check, rollback, and
  `orca skills update --all`. The latest run (1.4.308 → 1.4.311, 2026-12-16) passed.
- The swap checks nothing about the workflow: no turn lease, workers, task phases or
  alma-worker probe, and it does not freeze the coordinator.

So the owner chose to build only what is missing: `scripts/orca_upgrade_gate.py`. The
swap keeps the upgrade, and the separate skills automation is dropped.

| Host | Orca | Who changes its version |
|---|---|---|
| alma-worker (worker VM) | headless `orca-worker.service`; `orca status --environment alma-worker --json` reports `runtime.appVersion` and `remoteUpdateSupport: manual-service-update-required` | pve-orchenv: `worker_host_orca_version` in `ansible/roles/worker_host/vars/main.yml`, applied by the owner (`worker_action=configure`) |
| ntnsg-rh3 (coordinator) | desktop app `orca-ide`, Orca serve, CLI shim | the OrcaUP swap, behind the gate |

alma-worker stays the canary, and the gate never touches it. An upgrade made there any other
way (OrcaUP has done so through a systemd drop-in) is reverted by the next pve-orchenv
configure. The VM is upgraded first through
pve-orchenv (a person's PR, or Renovate's once Part B covers that pin), with a VM
snapshot as its rollback. The gate then lets RH3 upgrade only once alma-worker already
runs the target version and is healthy. Observed 2026-12-16: both hosts report 1.4.311
while pve-orchenv still pins 1.4.281, so the pin must be brought up to date before the
first gated upgrade.

- **Script** `scripts/orca_upgrade_gate.py`, stdlib, injected runner. `check` only
  reads; `freeze` and `unfreeze` change nothing but the coordinator automation's enabled
  flag and the gate's state file; `record-probe` writes only the probe record. It never
  changes Orca, and asks alma-worker only for its status and worker list.
- **Ops watch (extends Part A):** `scripts/bot_precheck.py ops` adds a read-only
  alma-worker finding from `orca status --environment alma-worker --json`: its
  `appVersion`, skew against RH3, and a mismatch with the pve-orchenv pin when a local
  pve-orchenv checkout is readable. An unreachable server is a finding, not an error.
- **Place in the swap:** the swap script calls the gate as `d3`, from its own systemd
  unit (an Orca worker that ran it would count as active work, and the restart kills it):
  `freeze --target <new>` after the checksum and before it stops the service, aborting
  on a non-zero exit; `unfreeze --target <new>` after its readiness check passes. After a
  rollback it does not unfreeze. The owner still starts each upgrade.
- **One swap script (D3S-312, 2026-12-24):** `scripts/orcaup/rh3-swap.sh` is the 1.4.314 swap with
  the new version and its checksum as arguments, so no upgrade starts from a copy of an old script.
  It is installed root-owned in `/opt/orca` before each upgrade; root never runs it from the
  checkout, which `d3` can write. `tests/test_rh3_swap.py` runs all of it against stand-ins.
- **Skipped gate (D3S-312):** the gate's state keeps `gated`, the last version upgraded through it.
  Sweepie reports `upgrade:ungated:rh3=<v>` when RH3 runs another one. While the coordinator is
  frozen for a version, that version counts as the swap in progress; the open outcome is reported.
  Nothing on the host stops root from swapping without the gate; this makes it visible.
- **Preflight (refuse and report on any):** a live turn lease; an unfinished coordinator
  run; a worker on RH3 or alma-worker that has neither reported a result nor provably
  exited; a task in `implementing`, `verifying` or `awaiting_review`; a governance
  record in `awaiting_merge`; an incomplete brief; `doctor` blockers; less than 2 GiB
  free; RH3 already on the target; alma-worker unreachable or not on the target; a probe
  record that does not match that upgrade (below). An unreadable answer is a refusal.
- **alma-worker probe record:** `~/.local/state/contract-master/alma-worker-probe.json`
  on RH3. The person who applied the pve-orchenv change writes it after the probe
  Dispatch passes, with `scripts/orca_upgrade_gate.py record-probe <dispatch-id>`; the
  script fills every field from read-only sources, never from the person's input:
  the Dispatch id, its final status and finish time (Orca orchestration, read-only),
  proof that the worker was released, `coordinator_credentials_blocked` (from the
  [Dispatch isolation result](../operations/runner-verification.md#alma-worker-upgrade-probe-isolation-result)),
  alma-worker's
  `appVersion` at record time, and the pve-orchenv pin it follows
  (`worker_host_orca_version` and the pve-orchenv commit that set it). The person also
  adds the matching evidence section to runner-verification.md, as for earlier
  probes. `record-probe` reads the isolation JSON without modifying it and
  refuses to record a pass if the result is missing, malformed, belongs to a
  different Dispatch or environment, or its isolation flag or
  `endpoint_reachable_from_rh3` is anything other than JSON `true` (an endpoint that
  was down makes the result inconclusive, never a pass). Preflight reads the record and refuses unless the probe passed, its
  `appVersion` and pin version both equal the target, alma-worker still reports that
  version, and the pin commit is the one pve-orchenv's `main` holds now. A missing,
  unreadable or older record is a refusal. (The manual plan's Gate 2 checks the server
  bind and repo ids, not a probe; its probe is Step 5.2.)
- **Freeze:** disable the coordinator automation, then run every check again, because a
  turn may have started, or run to its end, meanwhile; on any refusal, enable it. A
  coordinator somebody else disabled is a refusal. `unfreeze` enables it only when the gate
  froze it and RH3 is healthy on the target (runtime ready and connected, graph ready, CLI
  version, `doctor`); otherwise it stays frozen. A healthy service also proves the GNOME
  keyring: `orca-serve-keyring` tests it before it starts Orca.
- **State:** `~/.local/state/contract-master/orca-upgrade.json`. Ops watch reports
  `upgrade:<target>:<outcome>` until the outcome is `done`.
- **alma-worker first (canary, outside the gate):**
  1. The pve-orchenv change bumps `worker_host_orca_version` and, in the worker env
     file, `WORKER_ORCA_URL` and `WORKER_ORCA_SHA256` together: the URL contains the
     pinned version (`validate.yml` requires it) and the checksum is that artifact's
     64-character lowercase SHA-256. A pin without both is not applied.
  2. Before applying the change, the owner disables the coordinator automation and
     keeps it disabled through the canary probe. Follow the manual upgrade plan's
     Step 0.5 freeze checks, using `alma-worker` as the worker environment. Wait for
     any in-flight coordinator turn to finish, confirm no turn lease or dispatched
     coordinator run remains, and drain and settle existing Dispatches. Check both
     Orca servers and confirm the manager shows no active or unverified workers.
     If any Dispatch state is unknown, stop and follow the interruption procedure
     in Step 0.5. Take the rollback VM snapshot after these checks pass.
  3. The owner applies it (`worker_action=configure`); then check
     `orca project setups --environment alma-worker --json` (repo ids can change after
     an upgrade; worker-host.md), run one probe Dispatch from RH3 and write the probe
     record. Unfreeze only after the probe passes.
  - **Rollback:** restore the VM snapshot **and** have the pve-orchenv owner re-apply
    the previous `worker_host_orca_version` with its previous `WORKER_ORCA_URL` and
    `WORKER_ORCA_SHA256` (revert the pin change and run `worker_action=configure`).
    The snapshot alone does not revert the pin: the next configure would install the
    failed version again. The coordinator stays frozen until a probe passes on the
    restored version.
- **Rollback:** OrcaUP's swap restores the previous AppImage. The coordinator stays
  frozen until a person has checked RH3 and runs `unfreeze --target <restored version>`.
  The gate never rolls anything back.
- **Skills lock:** if `skills-lock.json` in contract-master changes, a person opens a
  governance PR; neither the swap nor the gate commits it.
- **Policy change (manual manager change):** orca.md "Orca upgrades on RH3" and one row in
  the ownership table of `workflow.md`. The guard is unchanged.
- **Probe harness:** `scripts/alma_worker_probe.py` writes
  `probe-isolation/<dispatch-id>.json` ([runner
  verification](../operations/runner-verification.md#alma-worker-upgrade-probe-isolation-result)).
  The real read-only probe on alma-worker (Dispatch `ctx_787e18ed955c`, Orca 1.4.311)
  passed and was recorded on 2026-12-19 ([evidence](../operations/runner-verification.md#alma-worker-upgrade-probe-evidence-2026-12-19)).
  An upgrade whose probe record is missing or does not match it is still refused. The
  runner model stays in the runner-verification.md evidence: no read-only Orca output
  reports it.

### Part B — Renovate onboarding (detection, no PRs yet)

- **Identity:** a dedicated GitHub App (working name `d3hl-renovate`) installed on the
  five product repositories, contents and pull-request write, issues write (for the
  Dependency Dashboard issue). Never `d3hl-codex` or `d3hl-orca`. Key in 1Password.
- **Runner:** self-hosted Renovate on ntnsg-rh3, started by one Orca automation
  (weekly), so Orca stays the only scheduler and no code goes to a hosted service.
  Pin the Renovate version.
  Design: [Renovate runner](renovate-runner.md).
- **Per repository `renovate.json`,** added by a normal Linear task in that repository:
  - `dependencyDashboardApproval: true` for all updates at first: Renovate lists drift
    on its dashboard issue in the product repository and opens nothing.
  - `minimumReleaseAge` 7 days, 30 days for majors.
  - `packageRules`: one weekly group for patch and minor updates per repository; majors
    one PR each; vulnerability alerts ungrouped and without the release-age wait.
  - `lockFileMaintenance` monthly.
  - pve-orchenv: a regex custom manager for `versions.env` (with
    `# renovate: datasource=… depName=…` comments added in the same task).
- **action1-dashboard** removes `pnpm-lock.yaml` (keeping `package-lock.json`, owner
  decision 2026-12-10) and records npm in its `AGENTS.md`. Because `allowed_scope`
  excludes both files (`tests/test_readiness.py` pins `pnpm-lock.yaml` out of scope),
  a person applies this change (temporarily relaxing phase B protection or using a
  one-off scope override), not a normal Linear task.

### Part C — `dependency_review` merge path (contract-master)

Renovate PRs are not Linear tasks and are not governance PRs, so today nothing can
merge them. Add a third path modelled on governance review (`governance.py`):

- A registry block per repository, `dependency_review`: `enabled`, `authors` (the
  Renovate App's bot login, `type: Bot`), `allowed_paths` (the manifests and lockfiles
  only), `checks` (registered check IDs). Changes to `dependency_review` itself stay
  human-merged, like `governance_review`.
- `review-scan` also discovers open PRs whose author matches `authors`, whose changed
  files are all inside `allowed_paths`, and whose head branch is Renovate's. Anything
  else is ineligible and left to a person.
- The rest is reused: `review-inspect` runs the snapshotted checks at the exact head,
  Antigravity reviews the diff and the release notes Renovate puts in the body (as
  data), `review-verify`, `review-merge` as `d3hl-codex`, `review-confirm` by Claude.
  A moved head resets the record; a human `CHANGES_REQUESTED` vetoes.
- No Linear writes for these records, as for governance PRs.
- Decided while building (2026-12-18): every commit must carry GitHub's own signature for the
  Bot, because an author name can be forged; a product repository's tip is its own, so
  `review-scan` first proves the registry checkout through the governance repository; other
  people's PRs there get no record; the first "changes" verdict escalates, because Renovate
  cannot act on corrections; a repository registers one review block, never both.
- Only subscription-tracker registers the block at first. Before the rollout, the runner
  (`config/renovate-runner.json`, `scripts/renovate_run.py`) needs a token that may push
  branches and open PRs for that repository only, and its forced dashboard approval lifted
  for the patch/minor group there.

### Part D — `allowed_scope` for major bumps

A major bump that needs code changes becomes a normal Linear task for DeepSeek, so the
manifests must be editable by a task. Registry change adding cf-mcp-gw and
action1-dashboard `package.json` and `package-lock.json` (owner 2026-12-10: npm, not
pnpm, for action1-dashboard).

A task that may edit `package.json` must not be able to redefine its own checks, so
the same change makes every check call its tool directly (`./node_modules/.bin/tsc`,
`node --test`) instead of `npm run`/`npm test` (cf-mcp-gw, corp-integrated-dashboard),
and `tests/test_readiness.py` forbids npm scripts in any registered check. The lockfile
still selects the tool versions; Antigravity reads that diff.

pve-orchenv stays out of task scope (owner 2026-12-10): `requirements-dev.txt` pins the
`test` and `lint` tools themselves, `versions.env` is operator-owned pinned build input
(its `AGENTS.md`), `ansible/requirements.yml` is not wanted yet, and
`bootserver/answer` is narrowed to `bootserver/answer/answer` and
`bootserver/answer/tests` so tasks cannot edit `bootserver/answer/pyproject.toml`
(installed editable by `checks.test`) or `bootserver/answer/requirements.txt`. Its
bumps come only as Renovate PRs (Part C) or from a person.

## Steps (test first)

1. **Part D governance PR** (independent; person-authored). `python3 -m contract_master
   validate-issue` style checks pass; unit suite passes.
2. **Part A**: tests in `tests/test_bot_precheck.py` for skills and skew findings first,
   then the change; full suite passes; update orca.md "Advisory bots" (Ops watch row).
3. **Part A2** (after Part A): tests first in `tests/test_orca_upgrade_gate.py` (each
   refusal, the freeze race, failed health staying frozen, the probe record) and
   `tests/test_bot_precheck.py` (alma-worker version, skew, pin and upgrade outcome), then
   the script and docs. Then the probe harness, and OrcaUP's swap script calls the gate.
   Before the first gated upgrade, a person brings the pve-orchenv pin, with its
   `WORKER_ORCA_URL` and `WORKER_ORCA_SHA256`, up to the version alma-worker runs, and the
   owner watches that upgrade.
4. **Part B**: owner creates the Renovate App and removes `pnpm-lock.yaml` / updates
   `AGENTS.md` in `action1-dashboard`; write one Linear task per repository for
   `renovate.json`; create the Orca automation; after one weekly run, every repository
   has a Dependency Dashboard issue and no PR.
5. **Part C**: tests first in `tests/test_governance.py` (or a new
   `tests/test_dependency_review.py`): a Renovate PR within `allowed_paths` becomes a
   record; one file outside, another author or a human commit makes it ineligible; a
   moved head resets; `dependency_review` changes are human-merged. Then the code, the
   registry blocks (human-merged), and docs in orca.md and `workflow.md`'s Governance
   PRs section.
6. **Rollout**: turn off `dependencyDashboardApproval` for the grouped patch/minor rule
   in one repository (subscription-tracker), watch two weeks of merges, then the rest.
   Majors stay behind dashboard approval.

## Acceptance

- Ops watch reports skills drift and host skew; quiet hours still show
  `skipped_precheck`.
- Each product repository has a Renovate Dependency Dashboard and opens PRs only as
  configured.
- A Renovate PR merges only after registered checks at its exact head, Antigravity's
  review and `d3hl-codex`'s approval and merge, and Claude's `review-confirm`.
- A Renovate PR touching any file outside `allowed_paths`, or with a non-Renovate
  commit, is never merged by automation.
- The OrcaUP swap on RH3 starts only after the gate passes and has frozen the
  coordinator, and only once alma-worker runs the target version and is probed. A failed
  health check leaves the coordinator frozen. The gate never changes alma-worker.
- The full suite passes.
