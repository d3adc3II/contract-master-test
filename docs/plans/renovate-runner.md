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
