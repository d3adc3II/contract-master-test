# Host maintenance: Orca drift and dependency updates

Manual manager change (`docs/policies/superpowers.md`, "Manual manager changes").
Status: in progress (revised 2026-12-16). Part A (D3S-189) and Part D (D3S-188) are merged;
Part A2 was redesigned without RH1, which was retired on 2026-12-16. Tracking issue: D3S-187.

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
- **Goal:** detected Orca app and skills drift is applied by a scripted upgrade
  automation (Part A2): skills automatically at a quiet hour, the app after one owner
  approval per version, alma-worker first (through pve-orchenv), then RH3, with
  preflight and rollback.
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

### Part A2 — scripted Orca upgrade automation (owner decision 2026-12-10)

The owner wants detected drift applied by automation, not by hand. A bot cannot do it
(bots never schedule; `worker-start` goes only to DeepSeek runners; a worker inside
Orca cannot survive an Orca restart), so the upgrade is a deterministic script started
by one Orca automation. No LLM runs the upgrade.

Revised 2026-12-16 (owner chose option 1): RH1, the original canary, is retired. Two
hosts remain, owned differently:

| Host | Orca | Who changes its version |
|---|---|---|
| alma-worker (worker VM) | headless `orca-worker.service`; `orca status --environment alma-worker --json` reports `runtime.appVersion` and `remoteUpdateSupport: manual-service-update-required` | pve-orchenv: `worker_host_orca_version` in `ansible/roles/worker_host/vars/main.yml`, applied by the owner (`worker_action=configure`) |
| ntnsg-rh3 (coordinator) | desktop app `orca-ide`, Orca serve, CLI shim | this script |

alma-worker stays the canary, but the script never touches it: a script upgrade would be
reverted by the next pve-orchenv configure. The VM is upgraded first through
pve-orchenv (a person's PR, or Renovate's once Part B covers that pin), with a VM
snapshot as its rollback. The script then upgrades RH3 only once alma-worker already
runs the target version and is healthy. Observed 2026-12-16: both hosts report 1.4.311
while pve-orchenv still pins 1.4.281, so the pin must be brought up to date before the
first app run.

- **Script** `scripts/orca_upgrade.py`, stdlib, injected runner, codifying the RH3
  phase of the manual [upgrade plan](orca-upgrade-rh1-rh3.md): freeze, back up, RH3,
  skills, unfreeze. Modes `--skills` and `--app`; `--dry-run` prints the steps and
  changes nothing. It never connects to alma-worker except for read-only status.
- **Ops watch (extends Part A):** `scripts/bot_precheck.py ops` adds a read-only
  alma-worker finding from `orca status --environment alma-worker --json`: its
  `appVersion`, skew against RH3, and a mismatch with the pve-orchenv pin when a local
  pve-orchenv checkout is readable. An unreachable server is a finding, not an error.
- **Trigger:**
  - Skills: an automation runs `--skills` at a quiet hour (weekdays 03:00 SGT) when
    Ops watch's state shows pending skill updates. No approval: low risk, and
    `orca skills update --all --force` keeps a backup of every replaced copy.
  - App: the owner approves each version with one action (`orca automations run
    <upgrade-id>`); the automation is otherwise disabled-by-schedule. The target
    version comes from Ops watch's finding, never from the agent.
- **Preflight (refuse and report on any):** a live turn lease; any active or
  unverified worker; a task in `verifying` or `awaiting_review` with a step in
  flight; a governance record mid-merge; Ops watch `doctor` blockers; less than the
  required free disk for the backup. `--app` also refuses unless alma-worker reports
  the target version (`orca status --environment alma-worker --json`), is reachable,
  and the alma-worker probe record matches that upgrade (below).
- **alma-worker probe record:** `~/.local/state/contract-master/alma-worker-probe.json`
  on RH3. The person who applied the pve-orchenv change writes it after the probe
  Dispatch passes, with `scripts/orca_upgrade.py --record-probe <dispatch-id>`; the
  script fills every field from read-only sources, never from the person's input:
  the Dispatch id, its final status and finish time (Orca orchestration, read-only),
  the runner probe result (model and worker release per
  [runner verification](../operations/runner-verification.md), and
  `coordinator_credentials_blocked` from the
  [Dispatch isolation result](../operations/runner-verification.md#alma-worker-upgrade-probe-isolation-result)),
  alma-worker's
  `appVersion` at record time, and the pve-orchenv pin it follows
  (`worker_host_orca_version` and the pve-orchenv commit that set it). The person also
  adds the matching evidence section to runner-verification.md, as for earlier
  probes. `--record-probe` reads the isolation JSON without modifying it and
  refuses to record a pass if the result is missing, malformed, belongs to a
  different Dispatch or environment, or its isolation flag or
  `endpoint_reachable_from_rh3` is anything other than JSON `true` (an endpoint that
  was down makes the result inconclusive, never a pass). Preflight reads the record and refuses unless the probe passed, its
  `appVersion` and pin version both equal the target, alma-worker still reports that
  version, and the pin commit is the one pve-orchenv's `main` holds now. A missing,
  unreadable or older record is a refusal. (The manual plan's Gate 2 checks the server
  bind and repo ids, not a probe; its probe is Step 5.2.)
- **Freeze:** disable the coordinator automation for the run and re-enable it only on
  success; on failure it stays disabled and Ops watch reports.
- **alma-worker first (canary, outside the script):**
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
  - No sudo rule is needed anywhere: RH3 runs as its own user and alma-worker is
    changed only by pve-orchenv.
- **RH3:** the upgrade restarts Orca serve, which runs the automation itself,
  so the RH3 phase runs detached (`systemd-run --user` transient unit) and writes its
  result to `~/.local/state/contract-master/orca-upgrade.json`. Ops watch reads it on
  its next run. Health checks: `orca --version`, `python3 -m contract_master doctor`,
  serve up, the GNOME keyring D-Bus bus reachable for Antigravity.
- **Rollback:** a failed RH3 health check restores RH3's `before-<version>` copy,
  restarts, and leaves the coordinator frozen for a person. alma-worker is never rolled
  back by the script.
- **Skills lock:** if `skills-lock.json` in contract-master changes, the script writes
  nothing to `main`; Ops watch reports it and a person opens a governance PR.
- **Policy change (manual manager change):** orca.md "Advisory bots" and the
  ownership table in `workflow.md` gain one row: the Orca upgrade automation may change
  the Orca app and skills on the coordinator host (RH3) only, only through
  `scripts/orca_upgrade.py`, only after its preflight. The guard is unchanged: the
  script is not a Claude session.

### Part B — Renovate onboarding (detection, no PRs yet)

- **Identity:** a dedicated GitHub App (working name `d3hl-renovate`) installed on the
  five product repositories, contents and pull-request write, issues write (for the
  Dependency Dashboard issue). Never `d3hl-codex` or `d3hl-orca`. Key in 1Password.
- **Runner:** self-hosted Renovate on ntnsg-rh3, started by one Orca automation
  (weekly), so Orca stays the only scheduler and no code goes to a hosted service.
  Pin the Renovate version.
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
3. **Part A2** (after Part A): tests first in `tests/test_orca_upgrade.py`: each
   preflight refusal, including `--app` refusing while alma-worker is behind the target
   version, unreachable, or without a probe record that matches the target version
   and the current pve-orchenv pin; the script never runs a mutating
   command against alma-worker; RH3 failure rolls back and leaves the coordinator
   frozen; skills mode never touches the app; `--dry-run` changes nothing; state file
   written on every outcome. Tests in `tests/test_bot_precheck.py` for the alma-worker
   version and skew findings. Then the script, the automations, the policy rows,
   `tests/test_docs.py` assertions. Before the first app run, a person brings the
   pve-orchenv pin, with its `WORKER_ORCA_URL` and `WORKER_ORCA_SHA256`, up to the
   version alma-worker runs. Tests also cover `--record-probe`: it reads every field
   from read-only sources and writes only the probe record. Cover missing, malformed,
   mismatched, failed and inconclusive (endpoint down) isolation results. First live use: `--dry-run`,
   then one skills run, then the next app version with the owner watching:
   alma-worker through pve-orchenv and a probe first, then `--app` on RH3.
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
- Skills updates apply at the quiet hour only after preflight passes; an app
  upgrade runs only after the owner's approval and only once alma-worker already runs
  the target version, and a failed RH3 health check rolls RH3 back and leaves the
  coordinator frozen. The script never changes alma-worker.
- The full suite passes.

## Open points for the owner

- Renovate App name, and whether it is installed on both orgs (d3-corp, d3hl).
- Whether the RH3 desktop app (`orca-ide`) can be upgraded unattended at all. (The
  RH1 `sudoers` question was dropped with RH1 on 2026-12-16.)
