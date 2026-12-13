"""D3S-203: validate-issue warns when an issue has more than 6 acceptance criteria."""
import json
import unittest

import test_adapters
from contract_master.adapters import Intake, validate_issue
from contract_master.contracts import ContractError
from support import WorkflowFixture

WARNING = "More than 6 acceptance criteria (7); consider splitting"


class SizeWarningTests(WorkflowFixture):
    # Same full() issue builder the adapter tests use; only acceptance_criteria varies here.
    full = test_adapters.AdapterTests.full

    def sized(self, count):
        """An executable issue whose machine block carries exactly `count` acceptance criteria."""
        full = self.full()
        issue = full["issue"]
        block = json.loads(issue["description"].split("```contract-master\n", 1)[1].rsplit("\n```", 1)[0])
        block["acceptance_criteria"] = ["Criterion " + str(number) for number in range(1, count + 1)]
        issue["description"] = "```contract-master\n" + json.dumps(block) + "\n```"
        return full

    def test_six_criteria_validate_without_warnings(self):
        report = validate_issue(self.registry, self.sized(6))
        self.assertTrue(report["valid"])
        self.assertEqual(report["warnings"], [])

    def test_seven_criteria_validate_with_one_warning(self):
        report = validate_issue(self.registry, self.sized(7))
        self.assertTrue(report["valid"])
        self.assertEqual(report["warnings"], [WARNING])

    def test_invalid_block_raises_contract_error_and_never_warns(self):
        bad_scope = self.sized(7)
        bad_scope["issue"]["description"] = bad_scope["issue"]["description"].replace('"src", "tests"', '"secrets"')
        with self.assertRaises(ContractError) as caught:
            validate_issue(self.registry, bad_scope)
        self.assertEqual(str(caught.exception), "Issue cannot expand registered scope")

    def test_tracking_parent_has_no_warnings(self):
        parent = self.full(children=[{"id": "child"}])
        parent["issue"]["description"] = "Tracking parent"
        self.assertEqual(validate_issue(self.registry, parent)["warnings"], [])

    def test_intake_queues_seven_criteria_issue_without_triage_comment(self):
        full = self.sized(7)

        class Source:
            def project_issues(self, *args):
                return [{"id": "issue-1", "identifier": "TEST-1"}]

            def issue(self, *args):
                return full

        result = Intake(self.manager, Source(), "workspace").reconcile()
        self.assertTrue(result[0]["queued"], result[0])
        with self.manager.store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            bodies = [json.loads(row["payload"])["body"] for row in db.execute("SELECT payload FROM outbox")]
        # A queued issue gets the normal eligible notice; an incomplete one gets an error TRIAGE comment.
        self.assertEqual(len(bodies), 1, bodies)
        self.assertTrue(bodies[0].startswith("TRIAGE: eligible; Claude planning."), bodies)


if __name__ == "__main__":
    unittest.main()
