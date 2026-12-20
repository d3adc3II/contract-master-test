import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contract_master import __main__ as cli
from contract_master import followup_draft
from contract_master.contracts import ContractError, ROOT, validate
from contract_master.store import Store

from support import A, B, FakeApp, WorkflowFixture

CARRY = followup_draft.CARRY_OVER
CORRECTION_1 = "Add missing empty-token rejection in src/parser.py"
CORRECTION_2 = "Reject whitespace-only token sequences in src/parser.py"
PASSED = "Keep valid input working"


class FollowupFixture(WorkflowFixture):
    def setUp(self):
        super().setUp()
        self.registry["repositories"]["example/repo"]["linear_label"] = "repo:example"
        self.issue.update(acceptance_criteria=["Reject malformed input", PASSED],
                          repo_labels=["repo:example"])

    def verify(self, verdict, passed, corrections):
        result = {"version": "1.0", "task_id": self.task_id, "author": "codex", "reviewed_commit": B,
                  "plan_revision": 1, "context_digest": self.reference["digest"], "verdict": verdict,
                  "acceptance_evidence": [
                      {"criterion": criterion, "passed": passed[criterion],
                       "evidence": "Independent evidence for " + criterion}
                      for criterion in self.issue["acceptance_criteria"]],
                  "checks": self.checks(B),
                  "corrections": list(corrections),
                  "diff_evidence": "git diff base..output reviewed independently"}
        self.manager.verify(self.task_id, self.token, result)

    def escalate(self):
        self.start()
        self.implement()
        self.verify("rework", {"Reject malformed input": False, PASSED: False},
                    [CORRECTION_1, CORRECTION_2])
        self.implement()
        self.verify("rework", {"Reject malformed input": False, PASSED: True},
                    [CORRECTION_1, CORRECTION_2])
        self.assertEqual(self.manager.task(self.task_id)["phase"], "escalated")

    def record_pull_request(self, commit=None):
        with self.manager.store.transaction() as db:
            task = Store.task(db, self.task_id)
            task["pull_request"] = {"number": 7, "url": "https://github.com/example/repo/pull/7",
                                    "opened_by": "coordinator",
                                    "commit": task["output_commit"] if commit is None else commit}
            Store.save(db, task)

    def escalated_with_pull_request(self):
        self.escalate()
        self.record_pull_request()

    def draft(self, **overrides):
        value = {"version": "1.0", "task_id": self.task_id,
                 "title": "Fix empty-token rejection",
                 "description": "The escalated attempt passed the valid-input criterion.\n\n"
                                "Only the empty-token and whitespace-token corrections remain.",
                 "goal": "Reject empty and whitespace-only tokens",
                 "acceptance_criteria": ["Reject empty tokens", "Reject whitespace tokens"],
                 "allowed_scope": ["src/parser.py"],
                 "root_cause": "The lexer skipped empty tokens at the start of the input.",
                 "corrections": [{"correction": CORRECTION_1, "criterion": "Reject empty tokens"},
                                 {"correction": CORRECTION_2, "criterion": "Reject whitespace tokens"}]}
        value.update(overrides)
        return value

    def outbox_rows(self):
        with self.manager.store.transaction(write=False) as db:
            return [dict(row) for row in db.execute(
                "SELECT key,issue,payload FROM outbox ORDER BY sequence")]

    def followup_rows(self):
        with self.manager.store.transaction(write=False) as db:
            return [dict(row) for row in db.execute("SELECT * FROM followups ORDER BY issue")]

    def state(self):
        return self.outbox_rows(), self.followup_rows()

    def assert_refused(self, reason, draft):
        before = self.state()
        with self.assertRaises(ContractError) as caught:
            self.manager.draft_followup(self.task_id, self.token, draft)
        self.assertIn(reason, str(caught.exception))
        self.assertEqual(self.state(), before)

    @staticmethod
    def block(body):
        matches = re.findall(r"```contract-master\s*\n(.*?)\n```", body, re.S)
        return json.loads(matches[0])


class DraftEnqueueTests(FollowupFixture):
    def test_valid_draft_enqueues_one_followup_and_two_outbox_rows(self):
        self.escalated_with_pull_request()
        output_commit = self.manager.task(self.task_id)["output_commit"]
        identifier = self.issue["identifier"]
        before = [row for row in self.outbox_rows() if row["issue"] == identifier]

        result = self.manager.draft_followup(self.task_id, self.token, self.draft())

        rows = self.followup_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["issue"], self.issue["issue_id"])
        self.assertEqual(rows[0]["task"], self.task_id)
        self.assertEqual(rows[0]["repo_id"], "example/repo")
        self.assertEqual(rows[0]["base_commit"], output_commit)
        self.assertIsNone(rows[0]["followup_issue"])

        after = [row for row in self.outbox_rows() if row["issue"] == identifier]
        new = [row for row in after if row["key"] not in {r["key"] for r in before}]
        self.assertEqual(len(new), 2)
        payloads = {json.loads(row["payload"])["kind"]: json.loads(row["payload"]) for row in new}
        self.assertEqual(set(payloads), {"draft_issue", "comment"})

        payload = payloads["draft_issue"]
        self.assertEqual(set(payload), {"kind", "title", "body", "team", "project", "labels", "related"})
        self.assertEqual(payload["title"], "Fix empty-token rejection")
        self.assertEqual(payload["team"], "TEST")
        self.assertEqual(payload["project"], "project-1")
        self.assertEqual(payload["related"], identifier)
        self.assertIn("needs-approval", payload["labels"])
        self.assertIn("repo:example", payload["labels"])
        self.assertEqual(result["labels"], payload["labels"])
        self.assertEqual(result["block"], self.block(payload["body"]))
        block = self.block(payload["body"])
        self.assertEqual(block["base_commit"], output_commit)
        self.assertEqual(block["repo_id"], self.issue["repo_id"])
        self.assertEqual(block["required_checks"], self.issue["required_checks"])
        self.assertTrue(payloads["comment"]["body"].startswith("FOLLOW-UP DRAFTED\n"))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "escalated")

    def test_second_draft_for_the_same_issue_is_refused(self):
        self.escalated_with_pull_request()
        self.manager.draft_followup(self.task_id, self.token, self.draft())
        self.assert_refused("already has a follow-up", self.draft())

    def test_followup_issue_cannot_get_its_own_followup_by_relation(self):
        self.escalated_with_pull_request()
        with self.manager.store.transaction() as db:
            db.execute("INSERT INTO followups(issue,task,repo_id,base_commit,draft_key,followup_issue)"
                       " VALUES(?,?,?,?,?,?)", ("other-issue", "task-other", "example/repo",
                                                "c" * 40, "other:draft", self.issue["issue_id"]))
        self.assert_refused("cannot get its own follow-up", self.draft())

    def test_followup_issue_cannot_get_its_own_followup_by_base_commit(self):
        self.escalated_with_pull_request()
        with self.manager.store.transaction() as db:
            db.execute("INSERT INTO followups(issue,task,repo_id,base_commit,draft_key,followup_issue)"
                       " VALUES(?,?,?,?,?,NULL)", ("other-issue", "task-other", "example/repo",
                                                   self.issue["base_commit"], "other:draft"))
        self.assert_refused("cannot get its own follow-up", self.draft())


class DraftRefusalTests(FollowupFixture):
    def test_a_task_that_is_not_escalated_is_refused(self):
        self.start()
        self.implement()
        self.assertEqual(self.manager.task(self.task_id)["phase"], "verifying")
        self.assert_refused("Only an escalated task", self.draft())

    def test_an_escalated_task_without_a_pull_request_is_refused(self):
        self.escalate()
        self.assert_refused("Escalated output commit is not published on its pull request", self.draft())

    def test_a_pull_request_at_another_commit_is_refused(self):
        self.escalate()
        # The attempt-1 commit was published; attempt 2 recorded B without pushing it.
        self.record_pull_request(commit=A)
        self.assert_refused("Escalated output commit is not published on its pull request", self.draft())

    def test_a_pull_request_without_a_recorded_commit_is_refused(self):
        self.escalate()
        with self.manager.store.transaction() as db:
            task = Store.task(db, self.task_id)
            task["pull_request"] = {"number": 7, "url": "https://github.com/example/repo/pull/7",
                                    "opened_by": "coordinator"}
            Store.save(db, task)
        self.assert_refused("Escalated output commit is not published on its pull request", self.draft())

    def test_a_scope_outside_the_escalated_scope_is_refused(self):
        self.escalated_with_pull_request()
        self.assert_refused("Follow-up scope must stay inside the escalated task's scope: docs",
                            self.draft(allowed_scope=["docs"]))

    def test_a_narrower_scope_inside_the_escalated_scope_is_accepted(self):
        self.escalated_with_pull_request()
        result = self.manager.draft_followup(self.task_id, self.token,
                                             self.draft(allowed_scope=["src/parser.py"]))
        self.assertEqual(result["block"]["allowed_scope"], ["src/parser.py"])

    def test_a_correction_missing_from_the_draft_is_refused(self):
        self.escalated_with_pull_request()
        draft = self.draft()
        draft["corrections"] = draft["corrections"][:1]
        self.assert_refused("Draft corrections must map each open correction exactly once", draft)

    def test_an_extra_correction_is_refused(self):
        self.escalated_with_pull_request()
        draft = self.draft()
        draft["corrections"] = draft["corrections"] + [
            {"correction": "An extra correction", "criterion": "Reject empty tokens"}]
        self.assert_refused("Draft corrections must map each open correction exactly once", draft)

    def test_a_correction_mapped_to_an_unknown_criterion_is_refused(self):
        self.escalated_with_pull_request()
        draft = self.draft()
        draft["corrections"][0]["criterion"] = "No such criterion"
        self.assert_refused("Correction maps to no draft acceptance criterion: " + CORRECTION_1, draft)

    def test_a_correction_mapped_to_the_carry_over_criterion_is_refused(self):
        self.escalated_with_pull_request()
        carry_line = CARRY + "\n- " + PASSED
        draft = self.draft(acceptance_criteria=["Reject empty tokens", carry_line])
        draft["corrections"][1]["criterion"] = carry_line
        self.assert_refused("Correction maps to no draft acceptance criterion: " + CORRECTION_2, draft)

    def test_a_description_holding_a_contract_master_block_is_refused(self):
        self.escalated_with_pull_request()
        description = ("Readable text\n\n```contract-master\n"
                       + json.dumps({"repo_id": "example/repo"}) + "\n```\n")
        self.assert_refused("Built follow-up block is invalid", self.draft(description=description))


class PublishedCommitTests(FollowupFixture):
    def test_open_pr_records_the_published_output_commit(self):
        self.start()
        self.implement()
        output_commit = self.manager.task(self.task_id)["output_commit"]
        record = self.manager.open_pr(self.task_id, self.token, FakeApp())
        self.assertEqual(record["commit"], output_commit)
        self.assertEqual(self.manager.task(self.task_id)["pull_request"]["commit"], output_commit)


class NoRepoLabelTests(FollowupFixture):
    def setUp(self):
        super().setUp()
        self.registry["repositories"]["example/repo"].pop("linear_label", None)
        self.issue.pop("repo_labels", None)

    def test_a_draft_without_repo_labels_gets_only_the_approval_label(self):
        self.escalated_with_pull_request()
        result = self.manager.draft_followup(self.task_id, self.token, self.draft())
        self.assertEqual(result["labels"], ["needs-approval"])
        payload = [json.loads(row["payload"]) for row in self.outbox_rows()
                   if json.loads(row["payload"])["kind"] == "draft_issue"]
        self.assertEqual(payload[0]["labels"], ["needs-approval"])


class DraftSchemaTests(unittest.TestCase):
    def draft(self):
        return {"version": "1.0", "task_id": "task-1", "title": "Fix empty-token rejection",
                "description": "Readable description.", "goal": "Reject empty tokens",
                "acceptance_criteria": ["Reject empty tokens"], "allowed_scope": ["src/parser.py"],
                "root_cause": "The lexer skipped empty tokens.",
                "corrections": [{"correction": "Add the rejection", "criterion": "Reject empty tokens"}]}

    def test_a_valid_draft_validates(self):
        validate("followup-draft", self.draft())

    def test_an_unknown_top_level_key_is_rejected(self):
        with self.assertRaises(ContractError):
            validate("followup-draft", dict(self.draft(), owner="claude"))

    def test_an_unknown_key_inside_corrections_is_rejected(self):
        draft = self.draft()
        draft["corrections"][0]["severity"] = "blocking"
        with self.assertRaises(ContractError):
            validate("followup-draft", draft)


class CarryOverTests(FollowupFixture):
    def test_the_manager_builds_one_carry_over_criterion_whatever_the_draft_says(self):
        self.escalated_with_pull_request()
        task = self.manager.task(self.task_id)
        expected = followup_draft.carry_over_criterion([PASSED])
        self.assertEqual(followup_draft.passed_criteria(task), [PASSED])
        variants = {
            "omitted": self.draft(),
            "edited": self.draft(acceptance_criteria=self.draft()["acceptance_criteria"] + [
                CARRY + "\n- " + PASSED + " (edited)"]),
            "exact": self.draft(acceptance_criteria=self.draft()["acceptance_criteria"] + [expected]),
        }
        blocks = {}
        for label, draft in variants.items():
            with self.subTest(case=label):
                block = followup_draft.build(task, draft)["block"]
                self.assertEqual(block["acceptance_criteria"][-1], expected)
                self.assertEqual(block["acceptance_criteria"].count(expected), 1)
                self.assertEqual([c for c in block["acceptance_criteria"] if c.startswith(CARRY)],
                                 [expected])
                blocks[label] = block
        self.assertEqual(blocks["omitted"], blocks["edited"])
        self.assertEqual(blocks["omitted"], blocks["exact"])


class FollowupCliTests(unittest.TestCase):
    def test_draft_followup_is_a_lease_report_command(self):
        args = cli.parser().parse_args(["draft-followup", "t", "k", "--file", "d.json", "--lease", "l"])
        self.assertEqual((args.file, args.task, args.token), ("d.json", "t", "k"))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            cli.parser().parse_args(["draft-followup", "t", "k", "--file", "d.json"])

    def test_draft_followup_passes_the_report_to_the_manager(self):
        with tempfile.TemporaryDirectory() as temp:
            draft = Path(temp) / "draft.json"
            draft.write_text('{"title": "Narrowed"}')
            with mock.patch.object(cli, "Manager") as manager:
                cli.run(cli.parser().parse_args(["draft-followup", "t", "k", "--file", str(draft), "--lease", "l"]))
        manager.return_value.draft_followup.assert_called_once_with("t", "k", {"title": "Narrowed"})

    def test_draft_followup_requires_file(self):
        with self.assertRaises(SystemExit):
            cli.parser().parse_args(["draft-followup", "t", "k", "--lease", "l"])


class FollowupDocsTests(unittest.TestCase):
    def read(self, path):
        return (ROOT / path).read_text()

    def test_coordinator_phases_name_the_followup_route_and_gate(self):
        phases = self.read("docs/operations/coordinator-phases.md")
        self.assertIn("draft-followup", phases)
        self.assertIn("mattpocock-skills:diagnosing-bugs", phases)
        self.assertNotIn("Until the outbox can send `draft_issue`", phases)

    def test_contracts_name_the_followup_draft_and_payload(self):
        contract = self.read("docs/contracts/v1.md")
        self.assertIn("followup-draft", contract)
        self.assertIn("draft_issue", contract)


if __name__ == "__main__":
    unittest.main()
