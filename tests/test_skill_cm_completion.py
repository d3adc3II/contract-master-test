import unittest

from contract_master.contracts import ROOT

PATH = ".claude/skills/cm-completion/SKILL.md"
REQUIRED_TERMS = (
    "author: claude",
    "d3hl-codex",
    "squash",
    "rebase",
    "merged commit",
    "accepted head",
    "CHANGES_REQUESTED",
    "worker_done",
    "outbox",
    "review-confirm",
    "docs/policies/workflow.md",
    "merge_receipt",
    "confirm-merge",
    "review-merge",
    "review-merge KEY --live",
    "no human reviewer's latest submitted decision across the PR",
    "neither a comment nor a pending review",
)
FORBIDDEN_TERMS = (
    "latest non-comment review",
    "Enqueue Done",
    "status enqueue receipt",
    "<merge-base>..<accepted-head>",
    "<base-before-merge>",
    "expected integration",
)


class CompletionSkillTests(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / PATH).read_text()

    def test_skill_exists_with_frontmatter_that_says_when_to_use_it(self):
        self.assertTrue(self.text.startswith("---\nname: cm-completion\n"))
        self.assertIn("\ndescription: Use when", self.text.split("\n---\n", 1)[0])
        self.assertLess(len(self.text.splitlines()), 500)

    def test_skill_covers_each_completion_rule(self):
        for term in REQUIRED_TERMS:
            self.assertIn(term, self.text, term)

    def test_skill_does_not_describe_a_separate_done_enqueue(self):
        # complete queues Done itself; there is no separate enqueue step.
        for term in FORBIDDEN_TERMS:
            self.assertNotIn(term, self.text, term)

    def test_skill_avoids_known_inaccuracies(self):
        flat = " ".join(self.text.split())
        self.assertNotIn("stop: run `confirm-merge` first", flat)
        self.assertNotIn("is not `CHANGES_REQUESTED` on that head", flat)

    def assert_all(self, *terms):
        flat = " ".join(self.text.split())
        for term in terms:
            self.assertIn(term, flat, term)

    def row(self, number):
        prefix = "| " + str(number) + " |"
        return next(line for line in self.text.splitlines() if line.startswith(prefix))

    def test_correspondence_is_one_tree_proof_on_a_single_parent_commit(self):
        self.assert_all(
            "git rev-list --parents -n 1 <merged>",
            "git merge-tree --write-tree <merged>^ <accepted-head>",
            "git rev-parse <merged>^{tree}",
            "exactly one parent",
            "content correspondence, not the merge method",
            "`github_app.py` `merge`",
            "`merging.py` `_merge`",
        )
        self.assertNotIn("the accepted head as a parent", " ".join(self.text.split()))
        for term in ("exactly one parent", "merge-tree --write-tree", "^{tree}"):
            self.assertIn(term, self.row(4), term)

    def test_only_registry_checks_count_on_the_merged_commit(self):
        self.assert_all(
            "`required_checks`",
            "`checks` snapshot",
            "`evidence.py` `merged_checks`",
            "`evidence.py` `tree_match`",
            "`governance.py` `confirm`",
            "a failing one on the merged commit is a HOLD",
            "an absent one is N/A",
            "never replace the registry checks",
        )
        self.assertIn("branch-protection", self.row(5))

    def test_pending_branch_protection_check_holds_until_it_finishes(self):
        self.assert_all(
            "a pending one (any status other than `completed`, including `queued`, "
            "`in_progress`, `waiting`, `requested` and `pending`) is a HOLD until it finishes",
            "then it is judged as failing (HOLD) or passing",
            "`github.py` `summarize_checks`",
        )
        self.assert_all("A pending check alone is a HOLD without a finding or escalation")
        self.assertIn("pending or fail", self.row(5))

    def test_complete_verdict_does_not_depend_on_the_command_it_allows(self):
        # Row 8 passes only after complete/review-confirm, which run only on COMPLETE.
        flat = " ".join(self.text.split())
        self.assertNotIn("only if every row is", flat)
        self.assert_all(
            "**COMPLETE** only if rows 1-7 are each Pass or N/A",
            "Row 8 is not a precondition",
            "Only on a COMPLETE verdict, record acceptance",
        )
        self.assertIn("after the command", self.row(8))
        self.assertLess(flat.index("give the verdict from rows 1-7"),
                        flat.index("Only on a COMPLETE verdict, record acceptance"))
        self.assertLess(flat.index("Only on a COMPLETE verdict, record acceptance"),
                        flat.index("After the command, fill row 8"))

    def test_hand_merged_escalated_governance_pr_has_no_completion_path(self):
        self.assert_all(
            "stays `escalated`",
            "never run `review-confirm`",
            "the checklist is N/A",
            "a person updates the checkout",
            "`governance.py` `intake`",
            "`governance.py` `refresh`",
        )
        self.assertNotIn("escalate if merged by a human", " ".join(self.text.split()))


if __name__ == "__main__":
    unittest.main()
