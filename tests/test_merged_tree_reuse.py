"""D3S-198: reuse verification checks only when the manager sees the merged tree equal the verified tree."""
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contract_master import __main__ as cli
from contract_master import evidence
from contract_master.contracts import ContractError

from support import WorkflowFixture, B, C
from test_governance import GovernanceFixture, KEY

TREE = "1" * 40
OTHER_TREE = "2" * 40


def trees(accepted, merged, same=True):
    return {"accepted_commit": accepted, "accepted_tree": TREE,
            "merged_commit": merged, "merged_tree": TREE if same else OTHER_TREE}


class TreeMatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        (self.repo / "README.md").write_text("content\n")
        self.git("add", ".")
        self.git("commit", "-qm", "head")
        self.head = self.git("rev-parse", "HEAD")
        # Same tree, different commit: what a squash merge of an up-to-date PR produces.
        self.git("commit", "-q", "--allow-empty", "-m", "squash")
        self.squash = self.git("rev-parse", "HEAD")
        (self.repo / "README.md").write_text("moved base\n")
        self.git("commit", "-qam", "different tree")
        self.moved = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], stderr=subprocess.PIPE).decode().strip()

    def test_equal_trees_are_reported_from_git(self):
        result = evidence.tree_match(self.repo, self.head, self.squash)
        self.assertEqual(result["accepted_commit"], self.head)
        self.assertEqual(result["merged_commit"], self.squash)
        self.assertEqual(result["accepted_tree"], self.git("rev-parse", self.head + "^{tree}"))
        self.assertEqual(result["accepted_tree"], result["merged_tree"])

    def test_different_trees_are_reported_as_different(self):
        result = evidence.tree_match(self.repo, self.head, self.moved)
        self.assertNotEqual(result["accepted_tree"], result["merged_tree"])

    def test_replacement_commit_cannot_mask_a_different_tree(self):
        baseline = evidence.tree_match(self.repo, self.head, self.moved)
        self.git("replace", self.moved, self.squash)

        self.assertEqual(evidence.tree_match(self.repo, self.head, self.moved), baseline)

    def test_an_unknown_or_abbreviated_commit_fails_closed(self):
        with self.assertRaises(ContractError):
            evidence.tree_match(self.repo, self.head, "f" * 40)
        with self.assertRaises(ContractError):
            evidence.tree_match(self.repo, self.head[:12], self.squash)
        with mock.patch.object(evidence, "git") as git:
            for value in ("--output=/tmp/x", "HEAD", None):
                with self.assertRaises(ContractError):
                    evidence.tree_match(self.repo, value, self.squash)
            git.assert_not_called()


class TaskReuseTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        self.start(); self.implement()
        self.manager.verify(self.task_id, self.token, self.verification())

    def reused(self):
        evidence = self.completion()
        evidence["checks"] = copy.deepcopy(self.manager.task(self.task_id)["verification"]["checks"])
        return evidence

    def refused(self, evidence, given):
        with self.assertRaises(ContractError):
            self.manager.complete(self.task_id, self.token, evidence, trees=given)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "awaiting_review")

    def test_matching_trees_reuse_the_verification_checks(self):
        given = trees(B, C)
        self.manager.complete(self.task_id, self.token, self.reused(), trees=given)
        task = self.manager.task(self.task_id)
        self.assertEqual(task["phase"], "done")
        self.assertEqual(task["completion"]["checks_reused"], given)
        with self.manager.store.transaction(write=False) as db:
            bodies = [row[0] for row in db.execute("SELECT payload FROM outbox")]
        self.assertTrue(any("checks_reused" in body for body in bodies))

    def test_reuse_is_refused_without_a_manager_tree_comparison(self):
        self.refused(self.reused(), None)

    def test_reuse_is_refused_when_the_trees_differ(self):
        self.refused(self.reused(), trees(B, C, same=False))

    def test_reuse_is_refused_when_the_trees_name_other_commits(self):
        self.refused(self.reused(), trees(C, C))
        self.refused(self.reused(), trees(B, B))

    def test_reuse_is_refused_for_results_that_differ_from_the_stored_verification(self):
        altered = self.reused(); altered["checks"][0]["evidence"] = "Claimed output"
        self.refused(altered, trees(B, C))
        failed = self.reused(); failed["checks"][0]["passed"] = False
        self.refused(failed, trees(B, C))
        renamed = self.reused(); renamed["checks"][0]["id"] = "other"
        self.refused(renamed, trees(B, C))
        mixed = self.reused(); mixed["checks"].append(self.checks(C)[0])
        self.refused(mixed, trees(B, C))

    def test_checks_on_the_merged_commit_still_complete_without_reuse(self):
        self.manager.complete(self.task_id, self.token, self.completion(), trees=trees(B, C, same=False))
        task = self.manager.task(self.task_id)
        self.assertEqual(task["phase"], "done")
        self.assertNotIn("checks_reused", task["completion"])

    def test_failed_checks_on_the_merged_commit_are_still_refused(self):
        bad = self.completion(); bad["checks"] = self.checks(C, False)
        self.refused(bad, trees(B, C))


class GovernanceReuseTests(GovernanceFixture):
    def setUp(self):
        super().setUp()
        self.record = self.verified()
        self.receipt = self.merge(self.app())["merge_receipt"]

    def completion(self, commit=None):
        merged = self.receipt["merged_commit"]
        return {
            "version": "1.0", "key": KEY, "author": "claude",
            "accepted_commit": self.record["head_sha"], "merged_commit": merged,
            "merger": self.receipt["merger"],
            "correspondence_evidence": "Merged tree matches the reviewed head",
            "acceptance_evidence": ["Acceptance reconfirmed on the merged commit"],
            "checks": [{"id": check_id, "commit": commit or merged, "passed": True,
                        "evidence": "independent check output"} for check_id in self.record["checks"]],
        }

    def reused(self):
        return dict(self.completion(), checks=copy.deepcopy(self.record["verification"]["checks"]))

    def given(self, same=True):
        return trees(self.record["head_sha"], self.receipt["merged_commit"], same)

    def refused(self, evidence, given):
        with self.assertRaises(ContractError):
            self.gov.confirm(KEY, evidence, trees=given)
        self.assertEqual(self.gov.get(KEY)["phase"], "merged")

    def test_matching_trees_reuse_the_verification_checks(self):
        done = self.gov.confirm(KEY, self.reused(), trees=self.given())
        self.assertEqual(done["phase"], "done")
        self.assertEqual(done["completion"]["checks_reused"], self.given())

    def test_reuse_is_refused_without_trees_or_when_they_differ(self):
        self.refused(self.reused(), None)
        self.refused(self.reused(), self.given(same=False))
        self.refused(self.reused(), trees(self.receipt["merged_commit"], self.receipt["merged_commit"]))

    def test_reuse_is_refused_for_altered_results(self):
        altered = self.reused(); altered["checks"][0]["evidence"] = "Claimed output"
        self.refused(altered, self.given())

    def test_checks_on_the_merged_commit_still_complete(self):
        done = self.gov.confirm(KEY, self.completion(), trees=self.given(same=False))
        self.assertEqual(done["phase"], "done")
        self.assertNotIn("checks_reused", done["completion"])


class CliTreeTests(unittest.TestCase):
    """The CLI, not the evidence file, supplies the tree comparison."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = self.root / "registry.json"
        self.registry.write_text(json.dumps({"repositories": {}}))
        self.report = self.root / "completion.json"
        self.report.write_text(json.dumps({"accepted_commit": B, "merged_commit": C}))

    def run_cli(self, *extra, command="complete"):
        positionals = ["T", "TOKEN"] if command == "complete" else [KEY]
        args = cli.parser().parse_args(["--registry", str(self.registry), "--database",
                                        str(self.root / "db.sqlite3"), command, *positionals,
                                        str(self.report), "--lease", "L", *extra])
        calls = []
        fake = mock.MagicMock()
        fake.complete.side_effect = lambda *a, **k: calls.append(k) or "ok"
        fake.confirm.side_effect = lambda *a, **k: calls.append(k) or "ok"
        with mock.patch.object(cli, "Manager", return_value=fake), \
                mock.patch.object(cli.governance, "Governance", return_value=fake), \
                mock.patch.object(cli.evidence, "tree_match", return_value=trees(B, C)) as match:
            cli.run(args)
        return calls[0], match

    def test_complete_with_a_workspace_passes_git_trees(self):
        for command in ("complete", "review-confirm"):
            with self.subTest(command=command):
                kwargs, match = self.run_cli("--workspace", str(self.root), command=command)
                match.assert_called_once_with(str(self.root), B, C)
                self.assertEqual(kwargs["trees"], trees(B, C))

    def test_complete_without_a_workspace_passes_no_trees(self):
        for command in ("complete", "review-confirm"):
            with self.subTest(command=command):
                kwargs, match = self.run_cli(command=command)
                match.assert_not_called()
                self.assertIsNone(kwargs["trees"])


if __name__ == "__main__":
    unittest.main()
