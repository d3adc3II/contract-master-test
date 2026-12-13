import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from contract_master import codex_verify, contracts
from contract_master.contracts import ROOT, ContractError

CHECKOUT = "/srv/verify-checkout"
A, B = "a" * 40, "b" * 40
SCHEMAS = ROOT / "contracts" / "v1"
TASK_VERDICT = {
    "version": "1.0", "task_id": "task-1", "author": "codex", "reviewed_commit": A, "plan_revision": 1,
    "context_digest": "c" * 64, "verdict": "pass",
    "acceptance_evidence": [{"criterion": "Reject malformed input", "passed": True, "evidence": "diff reviewed"}],
    "checks": [{"id": "unit", "commit": A, "passed": True, "evidence": "suite passed"}],
    "corrections": [], "diff_evidence": "git diff base..output reviewed"}
GOVERNANCE_VERDICT = {
    "version": "1.0", "key": "example/repo#1", "author": "codex", "head_sha": A, "base_sha": B, "verdict": "pass",
    "acceptance_evidence": [{"criterion": "Scope stays bounded", "passed": True, "evidence": "diff reviewed"}],
    "checks": [{"id": "unit", "commit": A, "passed": True, "evidence": "suite passed"}],
    "corrections": [], "diff_evidence": "git diff base..head reviewed"}


class FakeRunner:
    """Stands in for subprocess.run; answers git status and the codex exec run."""

    def __init__(self, message=None, returncode=0, stderr="", dirty="", timeout=False):
        self.calls, self.message, self.returncode = [], message, returncode
        self.stderr, self.dirty, self.timeout = stderr, dirty, timeout
        self.schema_seen = None

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[0] == "git":
            return SimpleNamespace(returncode=0, stdout=self.dirty, stderr="")
        if self.timeout:
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        self.schema_seen = json.loads(Path(argv[argv.index("--output-schema") + 1]).read_text())
        if self.message is not None:
            text = self.message if isinstance(self.message, str) else json.dumps(self.message)
            Path(argv[argv.index("--output-last-message") + 1]).write_text(text)
        return SimpleNamespace(returncode=self.returncode, stdout="", stderr=self.stderr)

    def codex_runs(self):
        return [(argv, kwargs) for argv, kwargs in self.calls if argv[0] == "codex"]


class CodexVerifyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.prompt = self.dir / "prompt.md"
        self.prompt.write_text("Review the diff.\nReturn the verdict.")
        self.output = self.dir / "verdict.json"

    def run_verify(self, runner, checkout=CHECKOUT, schema="verification-result"):
        return codex_verify.run(checkout, str(self.prompt), str(SCHEMAS / (schema + ".schema.json")),
                                str(self.output), runner=runner)

    def test_verdict_uses_the_fixed_read_only_argv(self):
        runner = FakeRunner(TASK_VERDICT)
        result = self.run_verify(runner)
        self.assertEqual(result, {"outcome": "verdict", "verdict": "pass", "output": str(self.output)})
        self.assertEqual(json.loads(self.output.read_text()), TASK_VERDICT)
        [(argv, kwargs)] = runner.codex_runs()
        self.assertEqual(argv[:10], ["codex", "exec", "--sandbox", "read-only", "--ephemeral", "--model",
                                     "gpt-6-luna", "-c", "model_reasoning_effort=high", "--output-schema"])
        self.assertEqual(argv[argv.index("--cd") + 1], CHECKOUT)
        self.assertEqual(argv[-1], "Review the diff.\nReturn the verdict.")
        for flag in ("--dangerously-bypass-approvals-and-sandbox", "--full-auto", "--approve-for-me", "--profile",
                     "-p", "workspace-write", "danger-full-access"):
            self.assertNotIn(flag, argv)
        self.assertEqual(kwargs["cwd"], CHECKOUT)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], codex_verify.TIMEOUT)

    def test_codex_gets_a_strict_copy_of_the_contract_and_the_real_contract_is_unchanged(self):
        runner = FakeRunner(TASK_VERDICT)
        self.run_verify(runner)
        sent = runner.schema_seen
        real = contracts.schema("verification-result")
        self.assertEqual(sent["required"], real["required"])
        self.assertEqual(set(sent["properties"]), set(real["properties"]))
        self.assertFalse(sent["additionalProperties"])
        text = json.dumps(sent)
        for keyword in ("minLength", "uniqueItems", "minItems", "minimum", "pattern", "$schema", "$id"):
            self.assertNotIn('"' + keyword + '"', text)
        self.assertEqual(sent["properties"]["author"], {"type": "string", "enum": ["codex"]})
        self.assertIn("minLength", json.dumps(contracts.schema("verification-result")))

    def test_task_corrections_are_projected_as_anyof(self):
        runner = FakeRunner(TASK_VERDICT)
        self.run_verify(runner)
        sent = runner.schema_seen
        self.assertEqual(sent["properties"]["corrections"]["items"], {"anyOf": [
            {"type": "string"},
            {"type": "object",
             "properties": {"text": {"type": "string"},
                            "severity": {"type": "string", "enum": ["blocking", "advisory"]}},
             "required": ["text", "severity"], "additionalProperties": False}]})

        def empty_node(node):
            if node == {}:
                return True
            if isinstance(node, dict):
                return any(empty_node(child) for child in node.values())
            if isinstance(node, list):
                return any(empty_node(child) for child in node)
            return False

        self.assertFalse(empty_node(sent))

    def test_governance_schema_works(self):
        runner = FakeRunner(GOVERNANCE_VERDICT)
        result = self.run_verify(runner, schema="governance-verification")
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(json.loads(self.output.read_text()), GOVERNANCE_VERDICT)
        self.assertEqual(runner.schema_seen["properties"]["corrections"]["items"], {"type": "string"})

    def test_other_schemas_are_refused_before_codex_runs(self):
        runner = FakeRunner(TASK_VERDICT)
        with self.assertRaisesRegex(ContractError, "verification"):
            self.run_verify(runner, schema="plan")
        self.assertEqual(runner.codex_runs(), [])

    def test_wrong_author_or_contract_violation_writes_nothing(self):
        for verdict in (dict(TASK_VERDICT, author="antigravity"), dict(TASK_VERDICT, author="claude"),
                        dict(TASK_VERDICT, reviewed_commit="abc"), dict(TASK_VERDICT, diff_evidence="  "),
                        dict(TASK_VERDICT, extra=1)):
            with self.subTest(verdict=verdict), self.assertRaises(ContractError):
                self.run_verify(FakeRunner(verdict))
            self.assertFalse(self.output.exists())

    def test_quota_failures_defer_without_a_verdict(self):
        for stderr in ("ERROR: You’ve hit your usage limit. Try again at 3:00 PM.",
                       "ERROR: You've hit your usage limit for gpt-6-luna. Switch to another model now",
                       "ERROR: Quota exceeded. Check your plan and billing details.",
                       "ERROR: exceeded retry limit, last status: 429 Too Many Requests",
                       "stream error: rate limit reached"):
            with self.subTest(stderr=stderr):
                result = self.run_verify(FakeRunner(returncode=1, stderr=stderr))
                self.assertEqual(result["outcome"], "deferred")
                self.assertIn("Codex quota", result["reason"])
                self.assertFalse(self.output.exists())

    def test_other_failures_raise(self):
        cases = (FakeRunner(returncode=1, stderr="ERROR: not logged in"),
                 FakeRunner(returncode=1, stderr="", message=TASK_VERDICT),
                 FakeRunner(message=None),
                 FakeRunner(message="I think it passes."),
                 FakeRunner(message=["not", "an", "object"]),
                 FakeRunner(timeout=True))
        for runner in cases:
            with self.subTest(stderr=runner.stderr, message=runner.message), self.assertRaises(ContractError):
                self.run_verify(runner)
            self.assertFalse(self.output.exists())

    def test_checkout_must_be_clean_and_outside_the_temp_dir(self):
        runner = FakeRunner(TASK_VERDICT)
        with self.assertRaisesRegex(ContractError, "temp"):
            self.run_verify(runner, checkout=str(Path(tempfile.gettempdir()) / "verify-x"))
        self.assertEqual(runner.calls, [])
        dirty = FakeRunner(TASK_VERDICT, dirty=" M README.md\n")
        with self.assertRaisesRegex(ContractError, "clean"):
            self.run_verify(dirty)
        self.assertEqual(dirty.codex_runs(), [])


if __name__ == "__main__":
    unittest.main()
