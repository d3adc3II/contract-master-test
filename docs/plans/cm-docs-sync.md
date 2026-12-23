# cm-docs-sync skill

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Adds
one project skill and its test; no manager code or registry changes.

## Inferred purpose

The owner named the skill but gave no purpose. Inference: **keep the library and
documentation facts a plan relies on true and current.** That covers installed
versions, Context7 lookups, `read_documents`, and the reviewed route for facts that must
change. No document shows a different meaning of "docs sync". Sources:

- `docs/policies/context-and-security.md`, "Library documentation" and "Pinned context".
- `docs/contracts/v1.md`: the plan row, the runner paragraph (excerpts, nothing
  confidential in queries).
- `contracts/v1/plan.schema.json`: `documentation_sources` and `read_documents`.
- `contract_master/manager.py` `record_plan` (the gate on `documentation_entrypoints`
  and `dependency_versions`) and `intake` (the per-task policy snapshot).
- `docs/onboarding/repositories.md` and `docs/knowledge/sources.md`.
- `contract_master/governance.py` `registry_changes`, `config/registry.json`
  (`governance_review`) and `docs/plans/governance-pr-review.md`.

**Goal:** Claude plans from true, current documentation facts, and sends outdated
registry or knowledge facts to review instead of working around them.

## Split with cm-plan-contract

Owner decision, relayed by the coordinator while this change was in progress:
`cm-docs-sync` does not restate the plan contract format. `cm-plan-contract`, drafted in
its own PR, owns how to write the plan: the `record_plan` fields, the
`documentation_sources` format and its exact match to the registry `dependency_versions`
key and value, and the refusals `record_plan` gives. This skill points to it by name and
keeps installed versions, Context7 lookups, `read_documents` and the governance route.
The two PRs may merge in either order, so the test checks only the name, not that the
other skill exists. Until both merge, the pointer has no target.

**Non-goals:** a new gate, scheduler or doc-refresh job in `contract_master/`; any
change to `config/registry.json` or `docs/knowledge/`; checking product docs inside
target repositories; loading rules into DeepSeek or Antigravity (they do not load
skills).

## Approaches

1. **Chosen: project skill in `.claude/skills/cm-docs-sync/`.** It loads only when
   Claude plans or finds a stale fact, and is reviewed next to the policy it repeats.
2. More text in AGENTS.md. Rejected: loaded on every turn.
3. A manager command that compares lockfiles with `dependency_versions`. Rejected: new
   behavior, and no document asks for it.
4. The generic `context7-mcp` skill alone. Rejected: it does not know the plan
   contract, the registry gate or the governance route.

## Steps

1. Test first: `tests/test_skill_cm_docs_sync.py` checks the frontmatter, the 500-line
   limit, the required terms (including the name `cm-plan-contract`), that the plan
   format is not restated, and that registry fields are not edited to pass a plan. It
   failed before the skill was written, and again before the split rewrite.
2. Write `.claude/skills/cm-docs-sync/SKILL.md`, citing a source for every rule.
3. Run `python3 -m unittest discover -s tests -v`.
4. Open one PR; it merges under the governance rules.

The subagent pressure scenarios of `superpowers:writing-skills` were not run: the
dispatch for this change forbade subagents. The two earlier project skills also test
their text only.

## Settled (owner, 2026-12-09)

The v2 rulings, given after Antigravity's critique. No manager code changes.

1. **Library ID or registry key,** and
2. **meaning of `version`:** the field rules live in `cm-plan-contract`. `version` is the
   task snapshot's value for a registered library, otherwise the lockfile version at base.
3. **Drift:** as `cm-plan-contract` "Versions differ", including lockfile and manifest
   drift.
4. **Which host:** both execution hosts count. The registry pins the lower compatible
   version; a higher version on one host is not drift.
5. **No Context7 answer:** official `https://` docs in the same turn, noted "Context7
   unindexed"; on a transport or quota error retry once first, noted "Context7
   unavailable: <reason>". Never fabricate.
6. **Excerpts:** in `documentation_sources[].notes`, exact API calls in the steps. The
   task envelope carries the full plan.
7. **Refresh:** on every plan. After a runtime upgrade on either host, a reviewed PR
   outside the turns. No recurring job.
8. **Unregistered libraries:** a lookup whenever a step calls, configures or upgrades a
   third-party library. Code does not gate it.
