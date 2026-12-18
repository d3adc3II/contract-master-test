# Renovate runner (D3S-190)

Manual manager change (`docs/policies/superpowers.md`, "Manual manager changes"). Design approved by
the owner on 2026-12-17. Implements the runner of [Host maintenance, Part B](host-maintenance-bot.md).

## Why

The owner wants dependency drift in the five product repositories listed on a Dependency Dashboard
issue in each, and no pull request yet. The `d3hl-renovate` App exists and each repository gets its
`renovate.json` from its own Linear task (D3S-252 to D3S-256); nothing runs Renovate yet.

## Goals, non-goals, anti-goals

- **Goal:** one command runs the pinned Renovate once per organization and says, per repository,
  whether its dashboard exists. Orca starts it weekly.
- **Non-goal:** Renovate pull requests and their merge path (Part C, D3S-191).
- **Anti-goal:** a run that looks fine when a repository was not processed, or a `renovate.json`
  that can open or merge a pull request by itself.

## Approaches

| Option | Trade-off | Verdict |
|---|---|---|
| Official container, pinned by digest, rootless podman | 1.3 GB image; Renovate sees no host files | **chosen (owner, 2026-12-17)** |
| Private Node 24 and `npm install renovate` | smaller; Renovate runs with the user's access to this host | rejected |
| Work inside the automation's precheck | no agent needed; Orca stops a precheck at 600 s and reports nothing | rejected |

## Design

- `config/renovate-runner.json` (reviewed): version, image digest, App IDs, the 1Password key
  reference, installation and repositories per organization, and Renovate's `force` settings.
- `scripts/renovate_run.py [--live]`: for each organization, mint an installation token for its
  listed repositories, run the container, then read GitHub back. Without `--live`, Renovate runs with
  `dryRun: full` and the token cannot write anything.
- **Token:** Contents, Pull requests, Dependabot alerts and Metadata read; Issues write only with
  `--live`. So Renovate cannot push a branch or open a pull request, whatever a repository configures
  or someone ticks on a dashboard. Part C widens this.
- **Forced settings:** `automerge: false`, `dependencyDashboardApproval: true`, and the whole
  `vulnerabilityAlerts` object. Renovate applies a security alert as a rule with its own `force`,
  which wins over ours: in 45.39.2, forcing only the first two left a hostile `renovate.json` able to
  automerge security updates. A forced object replaces the defaults, so it is written out in full.
- **Onboarding** is off and a config file is required: a repository without `renovate.json` is
  reported as skipped, not as a failure.
- **Container:** no mounts, no capabilities. `--cgroups=disabled` because rootless podman cannot
  create a systemd cgroup from an Orca session; the host's podman configuration stays as it is.
- **Secrets:** the key goes from `op` to `openssl` through a pipe (`github_app.py`). The token reaches
  podman by environment variable name, never as an argument, and is removed from the saved log and the report.
- **Result:** JSON on stdout, exit 0 only if every repository is fine. A repository fails when Renovate
  did not finish it, logged an error for it, or (with `--live`) left no open dashboard; and whenever
  the App has an open pull request there. One organization failing does not stop the other. The log is
  in `~/.local/state/contract-master/renovate/<owner>.log`, readable by the owner only.

## Steps

1. Tests in `tests/test_renovate_run.py`, then `config/renovate-runner.json` and the script.
2. Docs: orca.md "Renovate runner" and the key rule in context-and-security.md.
3. Full suite: `python3 -m unittest discover -s tests -v`. Pull request.
4. Orca automation, created disabled: Mondays 10:00 Asia/Singapore.
5. After merge, with the key in 1Password: a dry run, then the owner approves the first `--live` run.
   It must prove that Renovate works with the read-only token. Then enable the automation.

## Acceptance

After one weekly run, every product repository has a Dependency Dashboard issue and no Renovate
pull request (D3S-190).

## Pull requests for registered repositories (D3S-191)

Design approved by the owner on 2026-12-18. Rollout of [Host maintenance, Part C](host-maintenance-bot.md).

### Why

`dependency_review` (merged in #184) can merge a Renovate pull request in subscription-tracker, but the
runner never lets one open. The owner wants Renovate's weekly patch/minor group opened as a pull request
there, majors still behind dashboard approval, and the other four repositories unchanged, then a
two-week watch before the next repository.

### Goals, non-goals, anti-goals

- **Goal:** for repositories listed in `pull_requests`, Renovate opens the weekly patch/minor group as a
  pull request that `review-scan` can accept: GitHub-signed commits, only `package.json` and
  `package-lock.json`, a `renovate/` branch.
- **Goal:** the runner, not the repository's `renovate.json`, keeps majors, lockfile maintenance and
  every other update type behind dashboard approval. `renovate.json` is in task scope, so it is no guard.
- **Non-goal:** automerge, other repositories, other managers (GitHub Actions, Docker).
- **Anti-goal:** a pull request in a repository not in `pull_requests`, a token that may write code
  anywhere else, or a run that reports success while an update type the owner did not open is open.

### Approaches

| Option | Trade-off | Verdict |
|---|---|---|
| Runner forces the rules per repository (`force.packageRules`) | the repository's own `packageRules` are ignored there; needs a dry-run proof | chosen 2026-12-18, **dropped 2026-12-19**: it also drops Renovate's vulnerability-alert rules (below) |
| Runner passes the rules as ordinary settings (`packageRules`, not forced) | security rules survive; a `renovate.json` rule could lift approval for majors, and any PR it opens still needs `dependency_review` | **chosen (owner, 2026-12-19, PR #186 review)** |
| `renovate.json` lifts approval for patch/minor | simpler; a task or a person could open majors by editing it | rejected |

### What Renovate 45.39.2 does with `force` (source, `lib/config/utils.ts`)

`mergeChildConfig` ends with `{ ...config, ...config.force }`, after every merge, including after each
package rule. So a top-level forced `dependencyDashboardApproval: true` can never be lifted for one
update type, and a forced `packageRules` replaces the repository's `packageRules` instead of being
added to them.

It also replaces the rules Renovate adds for vulnerability alerts: `detectVulnerabilityAlerts()`
(`lib/workers/repository/init/vulnerability.ts:162-173`) appends one rule per alert, with
`isVulnerabilityAlert` and the fixed version, to `config.packageRules`; the next merge restores the
forced array. A vulnerable direct dependency would become an ordinary update and a vulnerable
transitive one would lose its fix (Codex review of PR #186). So the runner forces no `packageRules`.
Ordinary `packageRules` from the runner come before the repository's own and are applied per update,
after the top-level settings; the dry run below must show the result before `--live`.

### Design

- **Config:** each installation may list `pull_requests`, a subset of its `repositories`.
  `pull_request_force` (top level, reviewed) holds the extra forced settings for those repositories.
- **Two runs per organization when needed:** the dashboard-only repositories run exactly as today. The
  `pull_requests` repositories run in their own container with their own token.
- **Token for `pull_requests` repositories, `--live` only:** Contents and Pull requests write, Issues
  write, Dependabot alerts and Metadata read, for those repositories only. A dry run keeps today's
  read-only token.
- **Forced settings for them** (`pull_request_force`): the common `force` without its top-level
  `dependencyDashboardApproval`, plus `platformCommit: "enabled"` (GitHub creates and signs the commits,
  which `review-scan` requires) and `enabledManagers: ["npm"]`. `automerge: false` and the full
  `vulnerabilityAlerts` object stay forced.
- **Ordinary rules for them** (`pull_request_rules`, passed as `packageRules`):
  1. every update type except `minor` and `patch`: `dependencyDashboardApproval: true`
     (majors keep `minimumReleaseAge: "30 days"`);
  2. `minor` and `patch`: `groupName: "weekly minor and patch updates"`,
     `dependencyDashboardApproval: false`.
- **Explicit switch (owner, 2026-12-19, PR #186 review):** the pull-request run exists only with
  `--pull-requests`. Without it every repository runs dashboard-only, as in D3S-190, so the weekly
  automation's unchanged `--live` command cannot open a pull request when this merges. The owner turns it
  on by changing the automation's command to `--live --pull-requests` after the dry run.
- **Pull requests read in full:** `/pulls` is read page by page before filtering by the App; more than
  1000 open pull requests fails that repository.
- **Result:** in a `pull_requests` repository an open App pull request is fine only on a `renovate/`
  branch; anywhere else it is still a problem. Pull requests are read from `/pulls`, which gives the
  branch.
- **subscription-tracker's `renovate.json`** needs no change: its `packageRules` come after the runner's
  and set no approval, and its top-level approval is overridden per update by the runner's rules.

### Steps

1. Tests first in `tests/test_renovate_run.py`: the split runs, each token's repositories and
   permissions (read-only in a dry run), the forced settings per run, the PR judgement, and that a
   repository in `pull_requests` but not in `repositories` is refused.
2. `config/renovate-runner.json` and `scripts/renovate_run.py`; docs in orca.md "Renovate runner".
3. Full suite, pull request, Antigravity review, merge.
4. Dry run with `RENOVATE_RUN_LOG_LEVEL=debug python3 scripts/renovate_run.py --pull-requests`: the log
   must show the patch/minor branch as not needing approval, majors and lockfile maintenance as pending
   approval, and only the npm manager. If not, stop and redesign.
5. The owner approves the first `--live --pull-requests` run and then changes the automation's command;
   the first pull request must pass `review-scan`.
6. The first `--live --pull-requests` run (2026-12-19) created the branch but no pull request:
   Renovate's status on the new branch was refused, because neither the App nor the token had
   commit statuses, and Renovate reports a refused status as `repository-changed`. The pull-request
   token now asks for `statuses` (write live, read in a dry run); dashboard tokens never do. The
   owner adds "Commit statuses: read and write" to `d3hl-renovate` on both installations, and the
   leftover branch was deleted so the next run starts clean.

### Acceptance

A Renovate patch/minor pull request opens in subscription-tracker only, with signed commits touching only
`package.json` and `package-lock.json`, and merges only through `dependency_review`; majors stay on
the dashboard; the other repositories get none.
