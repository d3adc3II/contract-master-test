# cm-plan-contract skill

Manual manager change, dispatched to a Claude worker through Orca on 2026-12-09
(`docs/policies/skills.md`, "Manual manager changes"). Adds one project skill and
its test; no manager code changes.

## Inferred purpose

The owner did not state it. **Inference:** the skill covers the planning phase of a
Linear task, where Claude turns a queued task into the plan contract and records it with
`record_plan` (`author: claude`). Sources:

- `docs/policies/superpowers.md`, "Phase mapping": the two planning rows
  (`brainstorming` non-interactive, then `writing-plans` into the plan contract).
- `docs/policies/workflow.md`, "Phase gates" step 1.
- `docs/contracts/v1.md`, the `plan` row, and `contracts/v1/plan.schema.json`.
- `contract_master/manager.py` `record_plan`, `_owned`, `_binding`, `pin_context`.

**Goal:** give Claude one procedure for a plan that the manager accepts and that a
DeepSeek worker can follow, with each refusal named by its real error text.

**Non-goals:** a new gate in `contract_master/`; writing Linear issues; rework
corrections (`superpowers:systematic-debugging` owns those); person-led contract-master
changes, which plan in `docs/plans/`; wiring the skill into the coordinator prompt.

## What the code adds to the policy wording

Checked against the code and a throwaway test on `8f2506b`:

- A recorded plan is final. `record_plan` runs only in `planning` and no transition
  returns there (`phases.py`), so `revision` is 1 for every task.
- The task envelope has no goal, description or comments (`manager.py` `envelope`), so
  the plan steps must carry what DeepSeek needs.
- `documentation_sources` must repeat the registry's `dependency_versions` key and value
  exactly (for example `node`, `24.22.2`), not a Context7 library ID.
- The manager checks no step content: not test-first order, files, check IDs, scope or
  superpowers version. Those rest on Claude.
- Every context bundle failure reports `Missing or corrupted required context`.

## Approaches

1. **Chosen: project skill in `.claude/skills/cm-plan-contract/`.** Loads only in
   planning and sits next to `cm-completion` and `cm-trust-review`.
2. More text in `docs/operations/coordinator-prompt.md`. Rejected: loaded every turn,
   and a chat-session planner does not read it.
3. Stricter plan schema or `record_plan` checks. Rejected here: it changes policy and
   contract behavior, which this task does not ask for.

## Steps

1. Test first: `tests/test_skill_cm_plan_contract.py` asserts the frontmatter, the
   500-line limit, the required terms, every `plan.schema.json` required field, that each
   quoted refusal exists in the manager source, and that nothing returns to `planning`.
   It fails before the skill is written.
2. Write `.claude/skills/cm-plan-contract/SKILL.md`, each rule citing its source.
3. Run `python3 -m unittest discover -s tests -v`.
4. Open one PR; it merges under the governance rules.

The `superpowers:writing-skills` pressure scenarios were not run: the dispatching task
forbids subagents. The test above is the only automated evidence.

## Settled (owner, 2026-12-09)

The v2 rulings, given after Antigravity's critique. They are in the skill; no manager code
changes. This change also names the skill in the coordinator prompt, which "Non-goals"
above left out.

1. **Planning question.** `claim`, then `handoff` with the questions in `blockers` and
   `next_action` "await clarification". Nothing is re-posted while it waits. A comment or
   prose answer is planned on the same task; only a machine-block change supersedes it.
2. **Replan.** None on the same task; `revision` is always 1. A new task needs a
   machine-block revision not used before. `workflow.md` now says so. Bundles pinned to an
   earlier commit keep the old wording until a new reviewed commit is pinned.
3. **Library identity.** `library_id` is the registry key, or the package name if
   unregistered. The Context7 ID goes in `notes`; `links` are `https://` only.
4. **Versions differ.** Check ntnsg-rh3, alma-worker and the target manifest. At or above
   the registered floor on both and compatible: proceed with the registered version and
   record the actual ones. Otherwise HOLD. Unblocking needs the owner's registry PR, a
   machine-block edit and `supersede`.
5. **No test path.** The test to write first is waived only for non-code steps or a
   repository with no test-runner check. Where the repository has one, executable code with
   tests left out of the issue is a HOLD.
6. **Bundle commit.** Keep pinned context. Otherwise the last `reviewed_master_commits`
   entry, a convention only, after checking the earlier entries are its ancestors.
7. **AGENTS.md.** Listed once in `read_documents`; both sources named in
   `investigation_evidence`.
8. **Undispatched supersede.** Evidence is phase `planning` or `ready`, `attempt` 0, no
   `dispatch_request_id`, no Orca receipts and an empty `worker-list --include-remote`.
   Otherwise the `orca.md` settlement rules apply.
9. **Coordinator prompt.** Names this skill and `cm-docs-sync`, and uses the `handoff`
   route; `plan` does not run on a HOLD.
