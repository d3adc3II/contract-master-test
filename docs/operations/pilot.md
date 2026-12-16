# One-repository pilot

## Prepared scope

- Project: Contract Master Automation (`aefa51f9-333f-4c60-96b8-e0f4fc534b7d`).
- Repository: `d3hl/contract-master`; only `docs/knowledge` may change.
- Task: add one short reusable note with a primary source and reproducible check.
- Check: registered `unit` suite. No deployment, credential changes or product code.
- Linear parent D3S-98; implementation D3S-99; pilot D3S-100 is blocked by D3S-99.
- Work budget: one issue, one active writer, initial implementation plus one rework.
- Antigravity verifies and reviews (Codex until 2026-12-06); the Codex App approves and merges; Claude checks merged result before Done; humans handle escalations.

Coordination was **enabled** at gate 7: one Orca scheduled automation runs the
coordinator turn (schedule `c0e63d16-c147-40b2-bb1b-5698891f2ff0` on `ntnsg-rh3`;
see [HANDOFF](HANDOFF.md) and `config/orca-automation.json`). Gate 8 **passed**
on 2026-10-30 (D3S-114 and D3S-115 Done). A separate
user-authorized [DeepSeek/OpenCode capability probe](runner-verification.md) passed
with its worker released. That probe used existing client authentication and did
not store/provision credentials. It does not assert production eligibility.

## Activation gates

Each gate keeps its rule and one line of current status. The dated evidence for
every gate is in [history](history.md#pilot-gate-evidence-to-2026-12-06).

1. Human reviews/merges the bootstrap. Record the reviewed master SHA, create a
   context bundle with `bundle SHA`, verify its digest and required documents.
   **Status:** done 2026-10-29; reviewed masters `26e14a8` and `b590eb4` are pinned.
2. Verify the configured target base and approved context. No executable issue may
   use a placeholder SHA. **Status:** done.
3. Apply the verified target-workspace model configuration, verify actual session
   model identity, and configure runner isolation. **Status:** done; workers run as
   `worker` on `alma-worker` since 2026-12-06 (D3S-160), probe Dispatch
   `ctx_05bbeaea27f2` ([evidence](runner-verification.md#alma-worker-probe-2026-12-06)).
   `rh1-d3` was retired on 2026-12-16 ([worker host](worker-host.md#previous-host-rh1-d3)).
4. Recheck Linear context completeness and project pagination after any Orca upgrade.
   Unknown relation shapes fail closed. **Status:** last rechecked 2026-11-26 on Orca
   1.4.274; recheck after the next upgrade.
5. Audit Linear's GitHub/GitLab workflow automations. Disable any merge/PR rule that
   can mark participating issues Done before final Claude confirmation. Use status-neutral `Related to D3S-123`
   associations, and audit branch/title auto-linking as well as closing keywords. Record a settings screenshot
   or admin receipt and date; set `merge_gate_audited` only after verification.
   **Status:** [audit](linear-status-audit.md) passes as of 2026-10-29; `merge_gate_audited=true`.
6. Create a dedicated Codex GitHub identity (GitHub App or machine user) with merge
   rights on the target only; keep its credential in 1Password. Require its approval
   in branch protection, record it as `merge_identity` (`login`, `type`) in the
   registry, and confirm no other bot can merge. The adapter requires Codex approval
   on the exact head, including after new commits, and refuses if a human's latest
   review requests changes. **Status:** done. `d3hl-codex` (App 5511451) is
   `merge_identity` and `github_apps.merge`; `d3hl-orca` (App 5516831) is
   `github_apps.pr`; both keys are in the 1Password vault `contract-master`, the only
   vault the service account reads. Branch protection: `contract-master` stays on
   phase A (its PRs are not opened by the manager, so a required `codex-verification`
   would block every merge); target repositories move to phase B (require
   `codex-verification` from App 5511451, push only `d3hl-codex`, no bypass) after
   their first `codex-merge`. Saved settings are under `.state/branch-protection/`.
7. Enable only the prepared pilot registry/runner and create **one** Orca scheduled
   automation with the documented `automations create` command. Use the coordinator
   prompt, existing manager workspace and Asia/Singapore timezone. Configure 1Password
   externally; never put secret values into the automation prompt/arguments.
   **Status:** done; the single scheduler is `c0e63d16-…` (`config/orca-automation.json`).
8. Create one executable issue using the issue template and real base SHA. Observe
   all ten scenarios with simulated fault injection before widening registration.
   **Status:** passed 2026-10-30 (D3S-114, D3S-115;
   [failure-scenarios.md](../knowledge/failure-scenarios.md)). The three findings from
   this gate are resolved: intake skips closed issues, the unsubmitted OpenCode prompt
   is handled in the coordinator prompt, and `codex exec` is no longer used.

## External configuration limits

Installed Orca exposes scheduled automations and Linear issue APIs. The available
Linear connector does not expose a verified setter for GitHub issue-status workflow
automations. A live DeepSeek capability probe is now verified; production
configuration and the external status settings are recorded in the gates above.
`automation_enabled=true` since gate 7; live dispatch still needs every per-task
gate. These are activation prerequisites, not extra plan approval for otherwise
eligible work.

## Abort and recovery

Disable the single Orca automation to pause new intake
(`automations edit c0e63d16-c147-40b2-bb1b-5698891f2ff0 --disabled`). Do not delete the manager
state, task workspace or context bundle. Preserve unknown worker authority and
inspect through Orca; never launch a replacement on timeout alone. Keep Linear
handoffs queued locally through outages. Resume with existing identity after the
host confirms state. Destructive cleanup or abandoning changes requires explicit
human direction.

## Simulation evidence

Run `python3 -m unittest discover -s tests -v`. The suite covers the ten required
scenarios plus malicious scope/check expansion, corrupt/unreviewed context,
workspace collisions, material revisions, stale snapshots, outbox concurrency,
ambiguous delivery and actual Git diff/check execution. Each fixture uses temporary
Git repositories and local SQLite state; it sends no live messages or model calls.
