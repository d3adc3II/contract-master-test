# Register a target repository

1. Confirm owner, repo identity, default base and explicitly allowed Linear project
   UUIDs. New projects are opt-in. Resolve stable IDs using Orca discovery.
2. Keep a concise target AGENTS.md linking target architecture, API contracts,
   setup and test commands. Add a shared-context loader instruction; cross-repo
   links alone do not load files. Copy [target directory template](../templates/target-AGENTS.md).
3. Add the registry entry: remote identity, Orca repo ID, base ref, local entry
   points, required shared files, narrow allowed paths, check IDs with argv/timeouts,
   installed dependency versions, planning/implementation/verification runners,
   Linear mapping and 1Password references. Never add a machine-specific checkout
   path; the host supplies workspace placement.
4. Review the master commit and build/pin its bundle. Verify required local docs at
   the task base. Existing sessions keep their previous bundle.
5. Prove the runner's editing, command, Git and structured-result capabilities in a
   disposable fixture. Capture client version, model identity, execution host,
   isolation/mount settings, test evidence and account reference. A simulated
   capability declaration is insufficient for `mode: live`.
6. Audit integration automation settings and the Codex merge identity. Record evidence
   before setting `merge_gate_audited`. Do not change team-wide settings casually;
   choose a dedicated team if existing projects require conflicting automations.
   Install both GitHub Apps on the repository. After its first successful
   `codex-merge`, apply phase B protection on the default branch: require
   `codex-verification` from App 5511451, allow only `d3hl-codex` to push, no bypass
   (see [pilot gate 6](../operations/pilot.md)).
7. Run the scenario suite and [bounded pilot](../operations/pilot.md). Enable only
   after its activation gates are met. Adding future repositories is a reviewed
   registry change, not an issue instruction.

A repository may opt in to bounded person-opened PR review with a
`governance_review` registry block: `enabled`, `authors` (login/type),
`allowed_paths`, `registry_fields` and check IDs. The block only authorizes the
path; it never dispatches tasks or writes Linear. Only the registered
`registry_fields` of an existing repository may change through this path. Every
other registry change — top-level keys, adding or removing a repository,
`merge_identity`, `github_apps`, `credential_references`, `merge_gate_audited`,
`governance_review` and `dependency_review` themselves, `linear_projects`, `url` and
`base_ref` — stays human-merged.

A product repository may opt in to merging Renovate's PRs with a `dependency_review` block:
`enabled`, `authors` (Bots only), `allowed_paths` (manifests and lockfiles only) and check
IDs. A repository registers one of the two blocks, never both
([workflow](../policies/workflow.md#dependency-prs)).

## Choosing a runner

Each repository names its DeepSeek runner with `runner_config` and the runner's `id` as
`implementation_runner`; both must change together. `config/deepseek-runner.json`
(`alma-worker`) is the default. `config/instabox-runner.json` (the instabox worker box)
is not enabled yet; its pilot repository is `subscription-tracker`
([plan](../plans/instabox-worker.md)).

## Repository labels

A registry entry may set `linear_label` (a Linear label starting with `repo:`) to
route issues by label. The label confirms, never chooses, the repository: the
issue's `contract-master` block still names `repo_id`. Intake refuses, with a
TRIAGE clarification and no dispatch, when an issue:

- carries more than one `repo:` label;
- carries a `repo:` label that no repository registers;
- carries a label registered to a different repository than its block names;
- lacks the label its block's repository registers.

Apply exactly one repository label to each executable issue for a labeled
repository. Other labels are ignored. Each label belongs to one repository
(`doctor` reports duplicates). Repositories without `linear_label`, such as
`d3hl/contract-master`, accept issues without a `repo:` label.

Registered repositories (D3S-109, 2026-10-30; corp-integrated-dashboard 2026-11-01;
pve-orchenv 2026-11-07; subscription-tracker 2026-11-29):

| Repository | Linear project | Label | Allowed scope | Checks |
|---|---|---|---|---|
| `d3hl/contract-master` | Contract Master Automation | none | `docs/architecture`, `docs/knowledge` | `unit` |
| `d3-corp/cf-mcp-gw` | Cloudflare MCP Gateway | `repo:cf-mcp-gw` | root plan/runbook `*.md`, `docs`, `package.json`, `package-lock.json`, `pilot.example.json` | `typecheck`, `docs`, `secrets`, `tests` |
| `d3-corp/action1-dashboard` | Action1 Dashboard | `repo:action1-dashboard` | `README.md`, `VALIDATION.md`, `CLOUDFLARE.md`, `features.md`, `dashboard/README.md`, `docs`, `package.json`, `package-lock.json`, `src`, `test` | `test` |
| `d3-corp/corp-integrated-dashboard` | Corp Integrated Dashboard | `repo:corp-integrated-dashboard` | `README.md`, `docs`, `src`, `server`, `package.json`, `package-lock.json`, `mcp-app.html`, `vite.mcp.config.ts` | `typecheck`, `build` |
| `d3hl/pve-orchenv` | PVE Orchestration Env | `repo:pve-orchenv` | `docs`, `build/README.md`, `bootserver/answer/answer`, `bootserver/answer/tests`, `ansible/roles`, `ansible/tasks`, `ansible/tests`, `ansible/{site,e2e_up,e2e_down,e2e_vars,worker,openbot}.yml` | `test`, `lint` |
| `d3hl/subscription-tracker` | Subscription Tracker | `repo:subscription-tracker` | `src`, `tests`, `package.json`, `package-lock.json`, `tsconfig.json`, `vitest.config.ts`, `.gitignore`, `README.md` | `test`, `typecheck` |

Use `repo:cf-mcp-gw` for Cloudflare setup and workflow tasks,
`repo:action1-dashboard` for Action1 tasks, including the Action1 dashboard, and
`repo:corp-integrated-dashboard` for the Vite/React corp integrated dashboard.
Target `AGENTS.md` stays out of scope so a worker cannot edit its own instructions.
All three `d3-corp` repositories are public (GitHub Free allows branch protection
only on public repositories). cf-mcp-gw and action1-dashboard are on phase B
protection since 2026-10-30, after their first `codex-merge` (cf-mcp-gw PR #7,
action1-dashboard PR #2): `main` requires `codex-verification` from App 5511451,
only `d3hl-codex` may push, and admins cannot bypass. Owner PRs there can no longer
merge outside a Contract Master task. corp-integrated-dashboard (registered
2026-11-01) is on phase A until its first `codex-merge`. Its tracked sample data
must stay fictional: the repository was briefly public with a real tenant snapshot,
which was removed by rewriting history. Checks on all three run
`npm ci --ignore-scripts` first and need Node.js 24 and registry.npmjs.org, no
credentials. Widening scope beyond docs is a
reviewed registry change. corp-integrated-dashboard was widened on 2026-11-01 for
the live-data feature (D3S-127): `src` and `package*.json` for the app and the
`@modelcontextprotocol/sdk` dependency, and `server` for a local 127.0.0.1 bridge
to the Action1 MCP gateway. `src/data/raw.ts` stays fictional; tasks may not
commit live tenant data, and `index.html`, `vite.config.ts`, `tsconfig.json` and
CI stay out of scope. It was widened again on 2026-11-02 for MCP App packaging
(D3S-132): `mcp-app.html` and `vite.mcp.config.ts`, the separate single-file entry
and build config for the MCP App. They sit beside the standalone build, which stays
out of scope; the MCP server lives in `server`.
action1-dashboard was widened on 2026-11-24 for the read-only gateway tools
(D3S-136): `src` for the gateway modules and `test` for their tests, checked by
the registered `test` check. Its `AGENTS.md`, CI configuration and credentials
stay out of scope.

`d3hl/pve-orchenv` (registered 2026-11-07) provisions Proxmox VE on bare metal: a
PXE boot server, the `bootserver/answer` Flask service and Ansible roles. Use
`repo:pve-orchenv` for its tasks. It is the first `d3hl` target besides the
manager, so it uses the `d3hl` App installations (176325322 orca, 176202750 codex),
which include it since 2026-11-07. It is on phase B since 2026-11-29, after its first
`codex-merge` (pve-orchenv PR #2, D3S-146): `main` requires `codex-verification` from
App 5511451, only `d3hl-codex` may push, and admins cannot bypass. Owner branches such as
`feat/pve-bare-metal-provisioning` can no longer merge outside a Contract Master task.
The phase A settings are saved under `.state/branch-protection/` for rollback. Its checks
are offline and need Python 3.12 on both hosts plus
PyPI and Ansible Galaxy, no credentials: `test` runs pytest for the answer service
and `lint` runs ansible-lint and yamllint, each in a fresh temporary venv. Because
`ansible/ansible.cfg` names `config/vault-pass`, `lint` passes a throwaway vault
password file; no check decrypts the vault. Tasks never run `make check`, `e2e-*`,
`bootserver-*` or anything that reaches real hosts. `inventory`, `config`,
`versions.env`, `Makefile`, lint configuration, `ansible/ansible.cfg`,
`ansible/requirements.yml`, `bootserver/answer/{pyproject.toml,requirements.txt}` and
the build and boot-server scripts stay out of scope; a new playbook needs a reviewed registry change. It was widened on 2026-12-01
for the worker VM (D3S-156): `ansible/worker.yml`, the planned playbook to provision,
start and destroy the worker VM through the Proxmox API. That playbook is operator-only:
tasks may write it and test it offline, but never run it. No check was added. `test`
collects only `bootserver/answer/tests`, so it covers the playbook's behaviour only once a
task adds offline tests there; this scope change adds none. `lint` runs `ansible-lint` on
`ansible/`, which includes the new playbook. It was widened again on
2026-12-24 for the OpenBot VM (D3S-323): `ansible/openbot.yml`, the planned playbook to
provision, start, destroy and configure that VM, under the same operator-only rule.

`d3hl/subscription-tracker` (registered 2026-11-29) is the owner's local, single-user
subscription tracker (TypeScript, Hono, `better-sqlite3`, Vitest). It was onboarded with
no code: its first commit holds only the approved design, the 6-task implementation plan
and `AGENTS.md`, so its checks were first proven on the runner probe's output. They
passed again on `main` after the first product task, D3S-139, merged as `dc2d141`. Each plan task becomes one Linear
issue, blocked by the previous one; an issue gets its `contract-master` block (with a real
base commit) only once its predecessor is merged. Use `repo:subscription-tracker`. Both
checks copy the working tree (without `.git`, `node_modules`, `dist`) into a temporary
directory and run `npm ci --ignore-scripts` there, so the checkout stays clean;
`better-sqlite3` ships a prebuilt linux-x64 binary, so no install script is needed. They
need Node.js 22 or newer and registry.npmjs.org, no credentials. The plan's `notify-send`
check and service smoke test need the owner's desktop session: they are manual acceptance
steps for the owner, never claimed by a worker. `AGENTS.md`, `docs` and CI stay out of
scope. It uses the `d3hl` App installations. It is on phase B since 2026-11-29, after
its first `codex-merge` (subscription-tracker PR #1): `main` requires
`codex-verification` from App 5511451, only `d3hl-codex` may push, and admins cannot
bypass. The phase A settings are saved under `.state/branch-protection/` for rollback.

The bootstrap registration is the manager itself for a narrow docs-only pilot.
Ordinary product tasks should target other registered repositories. The current
bootstrap implementation issue has wider scope than the pilot and is managed
manually; do not rewrite it into an automatically eligible task.
