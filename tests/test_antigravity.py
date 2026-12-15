import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from contract_master import antigravity
from contract_master.contracts import ContractError

CHECKOUT = "/srv/verify-checkout"
GOOD_BUS, STALE_BUS = "/tmp/dbus-good", "/tmp/dbus-stale"
MODELS = "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\ngemini-4-hydrogen-xhigh\tGemini 4 Hydrogen (XHigh)\n"
USAGE = ("Gemini Models\tWeekly Limit Remaining\t64%\t2026-12-12T22:00:34Z\n"
         "Gemini Models\tFive Hour Limit Remaining\t{five}%\t2026-12-06T13:00:34Z\n")
VERDICT = {"version": "1.0", "verdict": "pass", "author": "antigravity"}


class FakeRunner:
    """Stands in for subprocess.run; answers git, agy models, agy usage and the verdict run."""

    def __init__(self, five=71, result=None, dirty="", dirty_after="", status_after_returncode=0,
                 signed_in=(GOOD_BUS,)):
        self.calls, self.five, self.dirty, self.dirty_after = [], five, dirty, dirty_after
        self.status_after_returncode = status_after_returncode
        self.signed_in, self.verdict_ran = signed_in, False
        self.result = result if result is not None else {
            "status": "SUCCESS", "conversation_id": "conv-1", "structured_output": VERDICT}

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        bus = (kwargs.get("env") or {}).get("DBUS_SESSION_BUS_ADDRESS", "")
        signed_in = any(bus == "unix:path=" + path for path in self.signed_in)
        if argv[0] == "git":
            if self.verdict_ran:
                return SimpleNamespace(returncode=self.status_after_returncode, stdout=self.dirty_after, stderr="")
            return SimpleNamespace(returncode=0, stdout=self.dirty, stderr="")
        if argv[1:] == ["models"]:
            return SimpleNamespace(returncode=0, stdout=MODELS if signed_in else "", stderr="")
        if argv[1:] == ["usage"]:
            return SimpleNamespace(returncode=0, stdout=USAGE.format(five=self.five), stderr="")
        self.verdict_ran = True
        return SimpleNamespace(returncode=0 if self.result.get("status") == "SUCCESS" else 1,
                               stdout=json.dumps(self.result), stderr="")

    def verdict_runs(self):
        return [argv for argv, _ in self.calls if argv[0] == "agy" and argv[1:] not in (["models"], ["usage"])]


class AntigravityVerifyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.prompt = self.dir / "prompt.md"
        self.prompt.write_text("Review the diff.\nReturn the verdict.")
        self.schema = self.dir / "schema.json"
        self.schema.write_text("{}")
        self.output = self.dir / "verdict.json"

    def run_verify(self, runner, checkout=CHECKOUT, paths=(STALE_BUS, GOOD_BUS)):
        return antigravity.run(checkout, str(self.prompt), str(self.schema), str(self.output),
                               runner=runner, paths=list(paths))

    def test_verdict_uses_the_signed_in_bus_and_fixed_sandboxed_argv(self):
        runner = FakeRunner()
        result = self.run_verify(runner)
        self.assertEqual(result["outcome"], "verdict")
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(result["conversation_id"], "conv-1")
        self.assertEqual(json.loads(self.output.read_text()), VERDICT)
        [argv] = runner.verdict_runs()
        self.assertEqual(argv[:8], ["agy", "--sandbox", "--model", "gemini-4-hydrogen-xhigh", "--output-format",
                                    "json", "--json-schema", str(self.schema)])
        self.assertEqual(argv[8], "--settings")
        self.assertEqual(json.loads(argv[9]), {"permissions": {"allow": [
            "read_file(" + str(Path(CHECKOUT).resolve()) + ")"]}})
        self.assertEqual(argv[10], "--print=Review the diff.\nReturn the verdict.")
        self.assertEqual(len(argv), 11)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        kwargs = next(k for a, k in runner.calls if a == argv)
        self.assertEqual(kwargs["cwd"], CHECKOUT)
        self.assertEqual(kwargs["env"]["DBUS_SESSION_BUS_ADDRESS"], "unix:path=" + GOOD_BUS)
        self.assertEqual(kwargs["stdin"], antigravity.subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], antigravity.TIMEOUT)
        verdict_index = next(i for i, (a, _) in enumerate(runner.calls) if a == argv)
        self.assertIn(["git", "-C", CHECKOUT, "status", "--porcelain"],
                      [a for a, _ in runner.calls[verdict_index + 1:]])

    def test_denied_tools_raise_and_write_no_verdict(self):
        denied = [{"action": "read_file", "display_name": "ReadFile"}, {"action": "write_file"}]
        with self.assertRaises(ContractError) as caught:
            self.run_verify(FakeRunner(result={"status": "SUCCESS", "structured_output": None,
                                               "denied_actions": denied}))
        self.assertIn("read_file", str(caught.exception))
        self.assertIn("write_file", str(caught.exception))
        self.assertFalse(self.output.exists())
        with self.assertRaises(ContractError) as caught:
            self.run_verify(FakeRunner(result={"status": "SUCCESS", "structured_output": VERDICT,
                                               "denied_actions": denied}))
        self.assertIn("read_file", str(caught.exception))
        self.assertFalse(self.output.exists())

    def test_empty_denied_actions_is_ignored(self):
        result = self.run_verify(FakeRunner(result={"status": "SUCCESS", "structured_output": VERDICT,
                                                    "denied_actions": []}))
        self.assertEqual(result["outcome"], "verdict")

    def test_changed_checkout_after_the_run_refuses_the_verdict(self):
        with self.assertRaisesRegex(ContractError, "changed the verification checkout"):
            self.run_verify(FakeRunner(dirty_after="?? probe.txt\n"))
        self.assertFalse(self.output.exists())
        error = "Individual quota reached. Please upgrade your subscription to increase your limits."
        with self.assertRaisesRegex(ContractError, "changed the verification checkout"):
            self.run_verify(FakeRunner(dirty_after="?? probe.txt\n",
                                       result={"status": "ERROR", "error": error}))
        self.assertFalse(self.output.exists())

    def test_failed_status_after_the_run_refuses_the_verdict(self):
        runner = FakeRunner(status_after_returncode=128)
        with self.assertRaisesRegex(ContractError, "changed the verification checkout"):
            self.run_verify(runner)
        self.assertFalse(self.output.exists())
        self.assertEqual(len(runner.verdict_runs()), 1)

    def test_relative_schema_is_resolved_before_changing_checkout(self):
        runner = FakeRunner()
        schema = Path("contracts/v1/verification-result.schema.json")
        antigravity.run(CHECKOUT, self.prompt, schema, self.output, runner=runner, paths=[GOOD_BUS])
        [argv] = runner.verdict_runs()
        self.assertEqual(argv[argv.index("--json-schema") + 1], str(schema.resolve()))

    def test_no_signed_in_bus_stops_before_any_verdict_run(self):
        runner = FakeRunner(signed_in=())
        with self.assertRaisesRegex(ContractError, "not signed in"):
            self.run_verify(runner)
        self.assertEqual(runner.verdict_runs(), [])
        self.assertFalse(self.output.exists())

    def test_low_five_hour_quota_defers_without_a_verdict_run(self):
        runner = FakeRunner(five=9)
        result = self.run_verify(runner)
        self.assertEqual(result["outcome"], "deferred")
        self.assertIn("quota", result["reason"])
        self.assertEqual(runner.verdict_runs(), [])
        self.assertFalse(self.output.exists())

    def test_quota_error_during_the_run_defers(self):
        error = "Individual quota reached. Please upgrade your subscription to increase your limits."
        result = self.run_verify(FakeRunner(result={"status": "ERROR", "error": error}))
        self.assertEqual(result["outcome"], "deferred")
        self.assertIn("quota", result["reason"].lower())
        self.assertFalse(self.output.exists())

    def test_other_errors_raise(self):
        for error in ("authentication failed or timed out", "internal error"):
            with self.subTest(error=error), self.assertRaises(ContractError):
                self.run_verify(FakeRunner(result={"status": "ERROR", "error": error}))
        with self.assertRaises(ContractError):
            self.run_verify(FakeRunner(result={"status": "SUCCESS", "structured_output": None}))
        self.assertFalse(self.output.exists())

    def test_checkout_must_be_clean_and_outside_the_temp_dir(self):
        runner = FakeRunner()
        with self.assertRaisesRegex(ContractError, "temp"):
            self.run_verify(runner, checkout=str(Path(tempfile.gettempdir()) / "verify-x"))
        with self.assertRaisesRegex(ContractError, "clean"):
            self.run_verify(FakeRunner(dirty=" M README.md\n"))
        self.assertEqual(runner.calls, [])

    def test_candidates_start_with_the_user_bus(self):
        paths = antigravity.candidates()
        self.assertTrue(paths)
        self.assertTrue(paths[0].startswith("/run/user/"))


if __name__ == "__main__":
    unittest.main()
