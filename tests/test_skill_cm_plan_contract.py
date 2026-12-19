import re
import unittest

from contract_master import phases
from contract_master.contracts import ROOT, schema

PATH = ".claude/skills/cm-plan-contract/SKILL.md"
REQUIRED_TERMS = (
    "author: claude",
    "record_plan",
    "docs/policies/workflow.md",
    "mattpocock-skills:codebase-design",
    "docs/policies/skills.md",
    "exactly one reasonable thing",
    "outbox",
    "needs-approval",
    "test to write first",
    "`required_checks`",
    "`allowed_scope`",
    "rejected options",
    "verified absence",
    "`dependency_versions`",
    "`documentation_entrypoints`",
    "`required_context`",
    "installed plugin version",
    "pin-context",
    "flush-one",
    "`manager.py` `envelope`",
    "A recorded plan is final",
)
# The manager's refusal texts the skill quotes, and where each one is raised.
REFUSALS = {
    "Stale or absent ownership token": "manager.py",
    "Invalid phase: ": "phases.py",
    "Dependency no longer permits execution": "manager.py",
    "Task is blocked or requires replanning": "manager.py",
    "Report identity/context mismatch": "manager.py",
    "Missing or corrupted required context": "context.py",
    "Plan must explicitly load required guidance, local instructions and HANDOFF": "manager.py",
    "Plan revision mismatch": "manager.py",
    "Context7 documentation for installed dependency version is required": "manager.py",
    "Unreviewed master commit": "manager.py",
    "Retries retain original context": "manager.py",
    "Turn lease lost or not held; stop without writes": "turns.py",
}


class PlanContractSkillTests(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / PATH).read_text()
        self.flat = " ".join(self.text.split())

    def test_skill_exists_with_frontmatter_that_says_when_to_use_it(self):
        self.assertTrue(self.text.startswith("---\nname: cm-plan-contract\n"))
        self.assertIn("\ndescription: Use when", self.text.split("\n---\n", 1)[0])
        self.assertLess(len(self.text.splitlines()), 500)

    def test_skill_covers_each_planning_rule(self):
        for term in REQUIRED_TERMS:
            self.assertIn(term, self.flat, term)

    def test_skill_names_every_required_plan_field(self):
        for field in schema("plan")["required"]:
            self.assertIn("`" + field + "`", self.text, field)

    def test_quoted_refusals_are_what_the_manager_raises(self):
        for message, module in REFUSALS.items():
            self.assertIn(message.strip(), self.flat, message)
            source = (ROOT / "contract_master" / module).read_text()
            self.assertIn('"' + message + '"', source, message)

    def test_recorded_plan_cannot_be_revised(self):
        # The skill tells Claude the plan is final. Revisit it if a phase ever returns to planning.
        self.assertEqual(phases.OPERATIONS["record_plan"], ("planning",))
        self.assertFalse([source for source, targets in phases.TRANSITIONS.items() if "planning" in targets])

    def test_skill_states_each_settled_ruling(self):
        for term in (
            # 1: an open question
            "`blockers`", "await clarification", "Post nothing more while it waits",
            "Only a change to the machine block",
            # 2: replan
            "There is no same-task replan", "a machine-block revision not used before",
            # 3 and docs 1-2: library identity, version, links
            "the registry key (`node`, `python`)", "the package name", "Context7 ID goes in `notes`",
            "`https://` URLs only", "the lockfile version at `base_commit`",
            # 4 and docs 3: versions differ
            "ntnsg-rh3", "alma-worker", "`engines`", "`requires-python`", "registered floor",
            "lockfile or manifest drift", "HOLD", "Claude never opens the registry PR during a turn",
            "do not run `plan`",
            # 5: no test path
            "docs, config or other non-code", "no test-runner check",
            "If the repository has a test-runner check, executable code is in scope",
            # 6: bundle commit
            "last `reviewed_master_commits` entry", "git merge-base --is-ancestor",
            "the code does not enforce",
            # 7: AGENTS.md
            "List `AGENTS.md` once", "name both sources",
            # 8: superseding an undispatched task
            "`attempt` 0", "no `dispatch_request_id`", "no `orca_receipts`", "worker-list --include-remote",
            "docs/operations/orca.md",
            # docs 6 and 8: excerpts and unregistered libraries
            "excerpts go in `documentation_sources[].notes`", "Exact API calls go in the steps",
            "calls, configures or upgrades a third-party library",
        ):
            self.assertIn(term, self.flat, term)

    def test_skill_proposes_a_split_for_oversized_issues(self):
        for term in ("`validate-issue`", "more than 6 acceptance criteria", "propose a split to the person",
                     "never blocks intake"):
            self.assertIn(term, self.flat, term)

    def test_cited_files_exist(self):
        for path in set(re.findall(r"`((?:docs|contracts|config)/[\w./-]+\.(?:md|json))`", self.text)):
            self.assertTrue((ROOT / path).is_file(), path)


if __name__ == "__main__":
    unittest.main()
