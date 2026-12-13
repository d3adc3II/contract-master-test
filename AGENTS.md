# Contract Master directory

This repository owns shared automation contracts and operational knowledge. Product code,
tests, architecture and product API contracts belong to their owning repositories.

Read these documents explicitly before the work that needs them; links alone do not
load context. A coordinator turn starts with `preflight --hold` before these reads:
fixed code that takes the lease, reconciles and scans governance PRs, and never
flushes, merges, opens a PR or goes `--live`
([plan](docs/plans/preflight-idle-skip.md)); an idle turn stops there. A
coordinator turn reads them by phase after that, as
[the coordinator prompt](docs/operations/coordinator-prompt.md) says; Claude already
has the two documents CLAUDE.md imports and does not read them again:

- [Workflow and ownership](docs/policies/workflow.md): always (imported).
- [Portable contracts](docs/contracts/v1.md) and [schemas](contracts/v1/): before
  recording a plan or changing a contract.
- [Registry and onboarding](docs/onboarding/repositories.md): onboarding or a
  registry lookup.
- [Orca coordination and recovery](docs/operations/orca.md): before any lease, outbox,
  dispatch, verification, `settle-external` or governance step; read the sections
  that step needs.
- [Security and context](docs/policies/context-and-security.md): always.
- [Superpowers skills by phase](docs/policies/superpowers.md): always (imported).
- [Pilot and activation gates](docs/operations/pilot.md): before any `--live` command
  or activation change.
- [Current HANDOFF](docs/operations/HANDOFF.md): always.
- [Glossary](GLOSSARY.md) and [ADRs](docs/adr/): before naming a domain concept in
  an issue, plan or doc, or changing the area an ADR covers.
- Target-repository lessons, `docs/knowledge/repo-lessons/<repo>.md`: when planning
  a task in that repository, if the file exists.

Use Linear for requirements, plans, progress and HANDOFF. The manager is the only
Linear workflow writer. In a chat session with a person (never in a coordinator turn),
Claude writes the Linear issues and labels each `needs-approval` (again after any
description edit); the person removing that label is the approval, and Claude never
removes it. Orca is the only scheduler and coordinator. Claude investigates,
designs, plans and decides completion; DeepSeek implements and tests; Antigravity
independently verifies and reviews; the Codex GitHub App (`d3hl-codex`) approves and merges; humans handle escalations.
Never mark Done before the Codex App merge and final Claude confirmation. Maximum two
implementation attempts. Preserve unknown worker ownership across interruption.

Run `python3 -m unittest discover -s tests -v`. Keep secrets in 1Password; never commit
credentials or send confidential project data to Mem0. Use Bash/zsh on Linux and
PowerShell 7 on Windows. Detailed rules live in the linked documents.

## Beads

Beads (`bd`) tracks bugs in contract-master itself, and `bd remember` holds lessons
for agents working here. It is not the tracker for requirements or for work in target
repositories: Linear owns those. The SessionStart hook runs `bd prime`, which loads
the command reference; run it again after compaction or when Beads context is
missing.

Quick reference: `bd ready`, `bd show <id>`, `bd create "<title>" -t bug -p <0-4>
--description "<details>"`, `bd update <id> --claim`, `bd close <id>`,
`bd remember "<lesson>"`. Use `--json` for scripts. Beads writes commit to its
Dolt history; do not commit, push or run `bd dolt push` unless the person asks.

Do not rerun `bd setup claude` or `bd setup codex` here: they write their long
generated blocks back into this file and CLAUDE.md. Use `bd setup <recipe> --check`
to inspect an integration.
