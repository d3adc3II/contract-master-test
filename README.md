# Contract Master

Shared contracts and durable state for repository work coordinated by Orca.

```mermaid
flowchart TD
  P[Person or Claude chat writes a Linear issue] --> A{needs-approval?}
  A -->|yes| H[Held until a person removes the label]
  H --> O[Coordinator turn: reconcile and triage]
  A -->|no| O
  O --> C[Claude investigates and plans]
  C --> D[DeepSeek implements and tests]
  D --> PR[Manager opens the PR and runs registry checks]
  PR --> V[Antigravity verifies independently]
  V -->|blocking corrections, one rework| D
  V -->|second unresolved verification| E[Human escalation]
  V -->|pass| M[Codex App approves and merges]
  M --> F[Claude confirms the merged commit]
  F --> Done[Linear Done]
```

## How work runs

- **Issues.** Claude writes Linear issues only in a chat session with a person, never
  during a coordinator turn. Claude labels each one `needs-approval`, and only a person
  removes that label. Held, parent, `manual` and incomplete issues are among those not queued
  ([intake](docs/policies/workflow.md#intake)).
- **Roles.** For Linear tasks, Claude plans and decides completion; it does not implement or merge.
  DeepSeek implements, Antigravity verifies and the Codex App (`d3hl-codex`) merges.
  A person handles escalations and can veto a PR
  ([boundaries](docs/policies/workflow.md#boundaries)).
- **Attempts.** A task gets at most two implementation attempts
  ([phase gates](docs/policies/workflow.md#phase-gates)).
- **Linear writes.** Workflow writes (plans, comments, status, Done and HANDOFF) go
  through the manager outbox
  ([Claude-written issues](docs/policies/workflow.md#claude-written-issues)).
- **Governance and dependency PRs.** Registered registry, documentation and Renovate PRs
  get the same checks, verification and Codex App merge, with no task and no Linear write
  ([governance PRs](docs/policies/workflow.md#governance-prs)).
- **Changing contract-master itself.** A person asks Claude directly and Claude
  implements; the change is tracked as a `manual` issue and never queued
  ([manual manager changes](docs/policies/skills.md#manual-manager-changes)).

Start with [AGENTS.md](AGENTS.md). This repository contains policies, schemas,
registry, a Python standard-library manager, and automated simulations. Product
code, product tests and API contracts stay in target repositories.

```bash
python3 -m unittest discover -s tests -v
python3 -m contract_master doctor
python3 -m contract_master --help
```

No package install or API credential is needed for the simulations. Python 3.9+
and Git are required. Run from the repository root; the supported deployment is
this checkout (schemas and config are deliberately repository-owned assets).
On Windows use `py -3` from PowerShell 7 and configure the registry's check argv
for the installed Python executable.

[Workflow](docs/policies/workflow.md) · [Skills by phase](docs/policies/skills.md) ·
[Glossary](GLOSSARY.md) · [Contracts](docs/contracts/v1.md) ·
[Onboarding](docs/onboarding/repositories.md) · [Pilot](docs/operations/pilot.md) ·
[HANDOFF](docs/operations/HANDOFF.md)

Linear: [Contract Master Automation](https://linear.app/d3space/project/contract-master-automation-cd76eeeb4af9),
tracking [D3S-98](https://linear.app/d3space/issue/D3S-98),
implementation [D3S-99](https://linear.app/d3space/issue/D3S-99).

Automation is enabled: one Orca scheduled automation on ntnsg-rh3 runs the
[coordinator turn](docs/operations/coordinator-prompt.md). It ticks every two hours from
12:00 to 20:00 SGT, completes at most two scheduled turns a day and skips a tick with nothing to do
([settings](config/orca-automation.json)). DeepSeek runs on a sandboxed
[worker host](docs/operations/worker-host.md) (`worker` on `alma-worker`). Reviewed
master commits are pinned in the registry. [Activation gates](docs/operations/pilot.md)
record the setup; gate 8 passed on 2026-10-30.
