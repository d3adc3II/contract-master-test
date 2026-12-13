import argparse
import json
import tempfile
import unittest
from pathlib import Path

from contract_master import __main__ as cli
from contract_master.contracts import ContractError, ROOT, validate
from contract_master.manager import Manager, is_correction

from support import WorkflowFixture


def finding_bad_cases():
    """Every schema must reject each of these corrections items."""
    return {
        "unknown severity": [{"text": "Fix it", "severity": "critical"}],
        "extra key": [{"text": "Fix it", "severity": "advisory", "owner": "deepseek"}],
        "empty text": [{"text": "", "severity": "blocking"}],
        "whitespace text": [{"text": "   ", "severity": "advisory"}],
        "missing text": [{"severity": "blocking"}],
        "missing severity": [{"text": "Fix it"}],
    }


class FindingSchemaTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        self.start()
        self.implement()
        self.envelope = self.manager.envelope(self.manager.task(self.task_id))

    def report(self, corrections):
        return dict(self.verification(), corrections=corrections)

    def task(self, corrections):
        return dict(self.envelope, corrections=corrections)

    def test_string_and_object_findings_are_accepted(self):
        accepted = {
            "string": ["Add the missing empty-token rejection"],
            "blocking": [{"text": "Add the missing empty-token rejection", "severity": "blocking"}],
            "advisory": [{"text": "Wording could be clearer", "severity": "advisory"}],
            "mixed": ["Add the missing empty-token rejection",
                      {"text": "Wording could be clearer", "severity": "advisory"}],
        }
        for label, corrections in accepted.items():
            with self.subTest(case=label):
                validate("verification-result", self.report(corrections))
                validate("task", self.task(corrections))

    def test_unknown_severity_extra_key_empty_text_and_missing_key_are_rejected(self):
        for label, corrections in finding_bad_cases().items():
            with self.subTest(case=label):
                with self.assertRaises(ContractError):
                    validate("verification-result", self.report(corrections))
                with self.assertRaises(ContractError):
                    validate("task", self.task(corrections))

    def test_classifier_keeps_plain_strings_and_security_advisories_blocking(self):
        self.assertTrue(is_correction("Add the missing rejection"))
        self.assertTrue(is_correction({"text": "Any point", "severity": "blocking"}))
        self.assertFalse(is_correction({"text": "Wording could be clearer", "severity": "advisory"}))
        for text in ("File is world-writable", "Uses chmod 0777", "No secret redaction",
                     "TOKEN printed to the log", "sandbox escape", "no_log is ignored"):
            with self.subTest(text=text):
                self.assertTrue(is_correction({"text": text, "severity": "advisory"}))


class VerifySeverityTests(WorkflowFixture):
    def advisory(self, text="Wording could be clearer"):
        return {"text": text, "severity": "advisory"}

    def blocking(self, text="Add the missing empty-token rejection"):
        return {"text": text, "severity": "blocking"}

    def verify(self, verdict, corrections, result=None):
        report = self.verification() if result is None else result
        report["verdict"] = verdict
        report["corrections"] = corrections
        return self.manager.verify(self.task_id, self.token, report)

    def test_pass_with_advisory_findings_advances_to_awaiting_review(self):
        self.start(); self.implement()
        self.verify("pass", [self.advisory()])
        task = self.manager.task(self.task_id)
        self.assertEqual(task["phase"], "awaiting_review")
        self.assertEqual(task["verification"]["corrections"], [self.advisory()])

    def test_pass_with_a_string_finding_is_refused(self):
        self.start(); self.implement()
        with self.assertRaises(ContractError) as caught:
            self.verify("pass", ["Add the missing empty-token rejection"])
        self.assertIn("Passing verdict conflicts with evidence", str(caught.exception))

    def test_advisory_with_0777_is_a_correction_for_pass_and_rework(self):
        self.start(); self.implement()
        finding = self.advisory("Do not create files with 0777")
        with self.assertRaises(ContractError) as caught:
            self.verify("pass", [finding])
        self.assertIn("Passing verdict conflicts with evidence", str(caught.exception))
        self.verify("rework", [finding])
        self.assertEqual(self.manager.task(self.task_id)["phase"], "rework")

    def test_rework_with_advisory_only_is_refused(self):
        self.start(); self.implement()
        with self.assertRaises(ContractError) as caught:
            self.verify("rework", [self.advisory()])
        self.assertIn("Advisory findings do not need rework", str(caught.exception))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "verifying")

    def test_rework_with_no_findings_is_still_refused(self):
        self.start(); self.implement()
        with self.assertRaises(ContractError) as caught:
            self.verify("rework", [])
        self.assertIn("Rework needs actionable corrections", str(caught.exception))

    def failed_report(self, corrections):
        report = self.verification()
        report["verdict"] = "rework"
        report["corrections"] = corrections
        return report

    def test_rework_with_a_failed_criterion_and_advisory_only_is_refused(self):
        self.start(); self.implement()
        failed = self.failed_report([self.advisory("Fix parser")])
        failed["acceptance_evidence"][0]["passed"] = False
        with self.assertRaises(ContractError) as caught:
            self.manager.verify(self.task_id, self.token, failed)
        self.assertIn("Rework needs actionable corrections", str(caught.exception))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "verifying")

    def test_rework_with_a_failed_check_and_advisory_only_is_refused(self):
        self.start(); self.implement()
        failed = self.failed_report([self.advisory("Fix parser")])
        failed["checks"][0]["passed"] = False
        with self.assertRaises(ContractError) as caught:
            self.manager.verify(self.task_id, self.token, failed)
        self.assertIn("Rework needs actionable corrections", str(caught.exception))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "verifying")

    def test_raised_advisory_on_a_failed_criterion_reworks(self):
        self.start(); self.implement()
        verifier = self.failed_report([self.advisory("Fix parser")])
        verifier["acceptance_evidence"][0]["passed"] = False
        recorded = self.failed_report([self.blocking("Fix parser")])
        recorded["acceptance_evidence"][0]["passed"] = False
        self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        task = self.manager.task(self.task_id)
        self.assertEqual((task["phase"], task["attempt"]), ("rework", 1))

    def test_one_correction_reworks_then_escalates_at_attempt_two(self):
        self.start(); self.implement()
        self.verify("rework", [self.blocking()])
        self.assertEqual(self.manager.task(self.task_id)["phase"], "rework")
        self.implement()
        self.verify("rework", [self.blocking()])
        task = self.manager.task(self.task_id)
        self.assertEqual((task["phase"], task["attempt"]), ("escalated", 2))

    def test_raising_advisory_to_blocking_is_accepted(self):
        self.start(); self.implement()
        verifier = self.verification()
        verifier["corrections"] = [self.advisory("Possible edge case")]
        recorded = self.verification()
        recorded["verdict"] = "rework"
        recorded["corrections"] = [self.blocking("Possible edge case")]
        self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "rework")

    def assert_same_text_order_accepted(self, reverse):
        self.start(); self.implement()
        findings = [self.advisory("Fix parser"), self.blocking("Fix parser")]
        verifier = self.verification()
        verifier["verdict"] = "rework"
        verifier["corrections"] = list(findings)
        recorded = self.verification()
        recorded["verdict"] = "rework"
        recorded["corrections"] = list(reversed(findings)) if reverse else list(findings)
        self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "rework")

    def test_same_text_severities_are_accepted_in_verifier_order(self):
        self.assert_same_text_order_accepted(reverse=False)

    def test_same_text_severities_are_accepted_in_reverse_order(self):
        self.assert_same_text_order_accepted(reverse=True)

    def test_lowering_one_blocking_of_two_same_text_findings_is_refused(self):
        advisory, blocking = self.advisory("Fix parser"), self.blocking("Fix parser")
        for verifier in ([blocking, advisory], [advisory, blocking]):
            with self.subTest(verifier=verifier):
                with self.assertRaises(ContractError) as caught:
                    Manager._same_findings([advisory, advisory], verifier)
                self.assertIn("A recorded verdict cannot lower a blocking finding",
                              str(caught.exception))

    def assert_wrong_verifier_binding(self, field, value):
        self.start(); self.implement()
        verifier = self.verification()
        verifier["corrections"] = [self.advisory()]
        recorded = self.verification()
        recorded["corrections"] = [self.advisory()]
        verifier[field] = value
        with self.assertRaises(ContractError) as caught:
            self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        self.assertIn("Verifier output is for a different verification", str(caught.exception))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "verifying")

    def test_verifier_output_for_another_task_is_refused(self):
        self.assert_wrong_verifier_binding("task_id", "task-other")

    def test_verifier_output_for_another_commit_is_refused(self):
        self.assert_wrong_verifier_binding("reviewed_commit", "c" * 40)

    def test_verifier_output_for_another_plan_is_refused(self):
        self.assert_wrong_verifier_binding("plan_revision", 2)

    def test_verifier_output_for_another_context_is_refused(self):
        self.assert_wrong_verifier_binding("context_digest", "d" * 64)

    def test_matching_verifier_output_is_accepted(self):
        self.start(); self.implement()
        verifier = self.verification()
        verifier["corrections"] = [self.advisory()]
        recorded = self.verification()
        recorded["corrections"] = [self.advisory()]
        self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "awaiting_review")

    def test_lowering_a_blocking_finding_is_refused(self):
        self.start(); self.implement()
        verifier = self.verification()
        verifier["corrections"] = [self.blocking("Add the missing rejection"),
                                   {"text": "A plain object", "severity": "blocking"}]
        recorded = self.verification()
        recorded["verdict"] = "rework"
        recorded["corrections"] = [self.advisory("Add the missing rejection"),
                                   self.advisory("A plain object")]
        with self.assertRaises(ContractError) as caught:
            self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        self.assertIn("A recorded verdict cannot lower a blocking finding", str(caught.exception))

    def test_lowering_a_verifier_string_finding_is_refused(self):
        self.start(); self.implement()
        verifier = self.verification()
        verifier["corrections"] = ["Add the missing empty-token rejection"]
        recorded = self.verification()
        recorded["verdict"] = "rework"
        recorded["corrections"] = [self.advisory("Add the missing empty-token rejection")]
        with self.assertRaises(ContractError) as caught:
            self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        self.assertIn("A recorded verdict cannot lower a blocking finding", str(caught.exception))

    def assert_findings_differ(self, corrections):
        self.start(); self.implement()
        verifier = self.verification()
        verifier["corrections"] = [self.blocking()]
        recorded = self.verification()
        recorded["verdict"] = "rework"
        recorded["corrections"] = corrections
        with self.assertRaises(ContractError) as caught:
            self.manager.verify(self.task_id, self.token, recorded, verifier_output=verifier)
        self.assertIn("Recorded findings differ from the verifier output", str(caught.exception))

    def test_reworded_finding_text_is_refused(self):
        self.assert_findings_differ(
            [{"text": "Add the missing rejection", "severity": "blocking"}])

    def test_added_finding_text_is_refused(self):
        self.assert_findings_differ([self.blocking(), self.advisory("Extra point")])

    def test_removed_finding_text_is_refused(self):
        self.assert_findings_differ([])

    def test_envelope_normalizes_every_finding_to_an_object(self):
        self.start(); self.implement()
        self.verify("rework", ["Add the missing rejection",
                               {"text": "Wording could be clearer", "severity": "advisory"},
                               {"text": "Files are chmod 0777", "severity": "advisory"}])
        envelope = self.manager.prepare_dispatch(self.task_id, self.token, self.runner)
        self.assertEqual(envelope["corrections"], [
            {"text": "Add the missing rejection", "severity": "blocking"},
            {"text": "Wording could be clearer", "severity": "advisory"},
            {"text": "Files are chmod 0777", "severity": "blocking"},
        ])
        validate("task", envelope)


class VerifyCliTests(unittest.TestCase):
    def test_verify_refuses_without_the_verifier_output(self):
        with tempfile.TemporaryDirectory() as temp:
            registry = Path(temp) / "registry.json"
            registry.write_text(json.dumps({"repositories": {}}))
            args = argparse.Namespace(command="verify", registry=str(registry),
                                      database=str(Path(temp) / "manager.sqlite3"), task="task",
                                      token="token", file=str(Path(temp) / "result.json"),
                                      verifier_output=None, lease=None)
            with self.assertRaises(ContractError) as caught:
                cli.run(args)
        self.assertIn("--verifier-output", str(caught.exception))


class GovernanceFindingTests(unittest.TestCase):
    def payload(self, corrections):
        return {"version": "1.0", "key": "example/repo#1", "author": "antigravity",
                "head_sha": "a" * 40, "base_sha": "b" * 40, "verdict": "changes",
                "acceptance_evidence": [{"criterion": "Scope stays bounded", "passed": False,
                                         "evidence": "diff reviewed"}],
                "checks": [{"id": "unit", "commit": "a" * 40, "passed": True, "evidence": "suite passed"}],
                "corrections": corrections, "diff_evidence": "git diff base..head reviewed"}

    def test_governance_corrections_stay_plain_strings(self):
        validate("governance-verification", self.payload(["Correct the policy wording"]))
        with self.assertRaises(ContractError):
            validate("governance-verification",
                     self.payload([{"text": "Correct the policy wording", "severity": "blocking"}]))


class SeverityDocsTests(unittest.TestCase):
    def read(self, path):
        return " ".join((ROOT / path).read_text().split())

    def test_every_document_describes_the_severity_rule(self):
        prompt = self.read("docs/operations/verifier-prompt.md")
        for phrase in ("severity", "blocking", "advisory", "When unsure, blocking",
                       'pass" with advisory findings'):
            self.assertIn(phrase, prompt)

        contract = self.read("docs/contracts/v1.md")
        for phrase in ('"text"', '"severity"', "blocking", "advisory", "back-compatible"):
            self.assertIn(phrase, contract)

        prompt_lower = prompt.lower()
        self.assertIn("every failed check must have its own blocking finding", prompt_lower)

        workflow = self.read("docs/policies/workflow.md").lower()
        for phrase in ("only corrections cause rework", "advisory findings",
                       "a rework verdict always needs a correction"):
            self.assertIn(phrase, workflow)

        phases = self.read("docs/operations/coordinator-phases.md")
        for phrase in ("--verifier-output", "raise an advisory finding to blocking"):
            self.assertIn(phrase, phases)
        phases_lower = phases.lower()
        for phrase in ("do not raise a finding to make it pass",
                       "only if its text names that failed criterion or check",
                       "do not raise an unrelated one",
                       "run the verifier again", "escalate"):
            self.assertIn(phrase, phases_lower)
        self.assertIn("only if its text names that failed criterion or check", workflow)
        for phrase in ("never raises a finding to make it pass",
                       "does not raise an unrelated one",
                       "reruns the verifier for corrected output"):
            self.assertIn(phrase, workflow)

        skill = self.read(".claude/skills/cm-completion/SKILL.md")
        for phrase in ("advisory findings", "never create issues from them"):
            self.assertIn(phrase, skill)

    def test_documents_name_the_blocking_words_exception(self):
        phases = self.read("docs/operations/coordinator-phases.md")
        for sentence in (
                "An advisory finding whose text contains a word from `BLOCKING_WORDS` "
                "(`contract_master/manager.py`) counts as a correction, whatever its tag.",
                "A `pass` verdict is allowed only when no finding is a correction",
                "When every criterion and check passed and no finding is a correction, "
                "rework is refused"):
            self.assertIn(sentence, phases)
        self.assertNotIn("A `pass` verdict is allowed with advisory findings only.", phases)

        workflow = self.read("docs/policies/workflow.md")
        for sentence in (
                "a string or a `blocking` finding is a correction, and so is an `advisory` "
                "finding whose text contains a word from `BLOCKING_WORDS` "
                "(`contract_master/manager.py`); any other `advisory` finding is not, and "
                "only corrections cause rework.",
                "When every criterion and check passed and no finding is a correction, "
                "rework is refused",
                "Advisory findings that are not corrections never trigger rework on their own"):
            self.assertIn(sentence, workflow)
        self.assertNotIn("is a correction, an `advisory` finding is not", workflow)

    def test_governance_corrections_stay_plain_strings_in_the_shared_prompt(self):
        prompt = (ROOT / "docs/operations/verifier-prompt.md").read_text()
        section = prompt.split("Findings and severity:", 1)[1].split("Verdict:", 1)[0]
        self.assertIn("governance", section)
        self.assertIn("plain", section)


if __name__ == "__main__":
    unittest.main()
