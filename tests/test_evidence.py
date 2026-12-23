"""D3S-154: inspect_checkout reads the diff first, then runs each check in its own sandboxed clone."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contract_master import evidence
from contract_master.contracts import ContractError

from support import DirectSandbox

WRITE_AND_REPORT = ["python3", "-c", "import os; open('planted', 'w').write('x'); print(os.getcwd())"]

# Python 3.11 added the method to the bracketed name; before it, a failing subtest printed no result line,
# so the next test's result follows on the same line and stays.
DOTTED_NAMES = sys.version_info >= (3, 11)
SAMPLE_TESTS = '''import sys
import unittest


class Sample(unittest.TestCase):
    def test_plain_pass(self):
        pass

    def test_described_pass(self):
        """A described pass"""

    def test_noisy_pass(self):
        print("noise from a passing test", file=sys.stderr)

    def test_prints_ok_then_fails(self):
        print("ok", file=sys.stderr)
        self.fail("printed ok first")

    def test_described_prints_ok_then_fails(self):
        """A misleading failure"""
        print("connect ... ok", file=sys.stderr)
        self.fail("printed ok first")

    def test_subtest_failure(self):
        """A failing subtest"""
        with self.subTest(number=1):
            self.fail("subtest went wrong")

    def test_subtest_neighbour(self):
        pass

    def test_plain_failure(self):
        self.fail("plain went wrong")

    def test_described_failure(self):
        """A described failure"""
        self.fail("described went wrong")

    def test_error(self):
        raise RuntimeError("broke")

    @unittest.skip("not here")
    def test_skipped(self):
        pass

    @unittest.expectedFailure
    def test_expected(self):
        self.fail("known")
'''


class EvidenceFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "checkout"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        (self.repo / "README.md").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "src").mkdir()
        (self.repo / "src/app.py").write_text("VALUE = 1\n")
        self.git("add", ".")
        self.git("commit", "-qm", "change")
        self.output = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], stderr=subprocess.PIPE).decode().strip()


class InspectCheckoutTests(EvidenceFixture):
    def test_reads_the_diff_before_any_candidate_code(self):
        box = DirectSandbox()
        order = []
        real_git = evidence.git

        def spy(workspace, *args):
            if args[:1] == ("diff",):
                order.append("diff")
            return real_git(workspace, *args)

        def probe():
            order.append("probe")
            return DirectSandbox.probe(box)
        with mock.patch.object(evidence, "git", spy), mock.patch.object(box, "probe", probe):
            evidence.inspect_checkout(self.repo, self.base, self.output, ["src"],
                                      {"unit": {"argv": ["true"]}}, sandbox=box)
        self.assertEqual(order[-1], "probe")
        self.assertIn("diff", order)

    def test_each_check_runs_in_its_own_clone_at_the_output_commit(self):
        box = DirectSandbox()
        checks = {"one": {"argv": WRITE_AND_REPORT},
                  "two": {"argv": ["sh", "-c", "test ! -e planted && git rev-parse HEAD"]}}
        result = evidence.inspect_checkout(self.repo, self.base, self.output, ["src"], checks, sandbox=box)
        runs = [call[1] for call in box.calls if call[0] == "run"]
        self.assertEqual(len(set(runs)), 2)
        self.assertNotIn(str(self.repo.resolve()), runs)
        self.assertTrue(all(passed for passed in (c["passed"] for c in result["checks"])), result["checks"])
        self.assertTrue(result["checks"][1]["evidence"].endswith(self.output))
        self.assertFalse((self.repo / "planted").exists())
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_evidence_starts_with_the_isolation_in_force(self):
        box = DirectSandbox(refused=["evil.example:443 (not allowlisted)"])
        result = evidence.inspect_checkout(self.repo, self.base, self.output, ["src"],
                                           {"unit": {"argv": ["true"]}}, sandbox=box)
        first = result["checks"][0]["evidence"].splitlines()[0]
        self.assertEqual(first, "sandbox: direct test; net: host (none); refused: evil.example:443 (not allowlisted);"
                                " tree: clone " + self.output)
        self.assertEqual(result["isolation"]["refused"], ["evil.example:443 (not allowlisted)"])
        self.assertEqual(result["isolation"]["mechanism"], "direct")

    def check_of(self, argv):
        result = evidence.inspect_checkout(self.repo, self.base, self.output, ["src"],
                                           {"unit": {"argv": argv}}, sandbox=DirectSandbox())
        return result["checks"][0]

    def test_passing_test_lines_are_left_out_and_counted(self):
        (self.repo / "src/test_sample.py").write_text(SAMPLE_TESTS)
        self.git("add", ".")
        self.git("commit", "-qm", "tests")
        self.output = self.git("rev-parse", "HEAD")
        check = self.check_of([sys.executable, "-m", "unittest", "discover", "-s", "src", "-v"])
        lines = check["evidence"].splitlines()
        self.assertFalse(check["passed"])
        self.assertTrue(lines[0].startswith("sandbox: "), lines[0])
        self.assertEqual(lines[1], "omitted: " + ("3" if DOTTED_NAMES else "2")
                         + " passing unittest results; all other output is as printed")
        for gone in ("test_plain_pass", "test_described_pass", "A described pass"):
            self.assertNotIn(gone, check["evidence"])
        for kept in ("test_noisy_pass", "noise from a passing test", "test_plain_failure", "plain went wrong",
                     "test_described_failure", "A described failure ... FAIL", "test_error", "RuntimeError: broke",
                     "skipped 'not here'", "expected failure", "Ran 12 tests", "FAILED (",
                     "(test_sample.Sample.test_prints_ok_then_fails) ... ok\nFAIL" if DOTTED_NAMES else
                     "test_prints_ok_then_fails (test_sample.Sample) ... ok\nFAIL",
                     "A misleading failure ... connect ... ok\nFAIL", "A failing subtest ... "):
            self.assertIn(kept, check["evidence"])

    def test_output_without_passing_test_lines_is_unchanged(self):
        for text in ("build ... ok\nlint (strict) ... ok", "FAIL: test_x (m.C.test_x)\nbroken ... ok",
                     "test_x (m.C.test_x) ... ok\n\nmore\nFAIL",
                     "test_a (m.C)\nA failing subtest ... test_b (m.C) ... ok",
                     "test_x (m.C.test_x) ... FAIL\nsetup ... ok", "test_x (m.C.test_x) ... ok, but slow"):
            with self.subTest(text):
                self.assertEqual(self.check_of(["printf", "%s", text])["evidence"].split("\n", 1)[1], text)

    def test_only_passing_test_lines_still_leave_evidence(self):
        text = self.check_of(["printf", "%s", "test_x (m.C.test_x) ... ok"])["evidence"]
        self.assertEqual(text.splitlines()[1:], ["omitted: 1 passing unittest results; all other output is as printed"])

    def test_unavailable_sandbox_stops_before_the_first_check(self):
        box = DirectSandbox(fail="no bwrap")
        with self.assertRaises(ContractError) as caught:
            evidence.inspect_checkout(self.repo, self.base, self.output, ["src"],
                                      {"unit": {"argv": ["true"]}}, sandbox=box)
        self.assertIn("Check sandbox unavailable", str(caught.exception))
        self.assertEqual(box.calls, [("probe",)])

    def test_default_is_the_bwrap_sandbox(self):
        with mock.patch.object(evidence, "Sandbox") as built:
            built.return_value = DirectSandbox(fail="stub")
            with self.assertRaises(ContractError):
                evidence.inspect_checkout(self.repo, self.base, self.output, ["src"], {"unit": {"argv": ["true"]}})
        built.assert_called_once_with()


    def test_clone_ignores_host_git_config_and_hooks(self):
        (self.repo / ".gitattributes").write_text("*.py filter=evil\n")
        self.git("add", ".")
        self.git("commit", "-qm", "attributes")
        output = self.git("rev-parse", "HEAD")
        with tempfile.TemporaryDirectory() as home:
            marker = Path(home) / "smudged"
            Path(home, ".gitconfig").write_text("[filter \"evil\"]\n\tsmudge = touch " + str(marker) + "\n")
            with mock.patch.dict("os.environ", {"HOME": home, "XDG_CONFIG_HOME": home}):
                result = evidence.inspect_checkout(self.repo, self.base, output, ["src", ".gitattributes"],
                                                   {"unit": {"argv": ["true"]}}, sandbox=DirectSandbox())
            self.assertTrue(result["checks"][0]["passed"])
            self.assertFalse(marker.exists())


class CommitChecksTests(EvidenceFixture):
    def test_runs_checks_without_a_scope_diff_for_the_merged_commit(self):
        result = evidence.commit_checks(self.repo, self.output, {"unit": {"argv": ["true"]}}, sandbox=DirectSandbox())
        self.assertEqual(result["commit"], self.output)
        self.assertEqual([(c["id"], c["commit"], c["passed"]) for c in result["checks"]], [("unit", self.output, True)])
        self.assertNotIn("diff", result)

    def test_refuses_a_checkout_at_another_commit_or_with_changes(self):
        with self.assertRaises(ContractError):
            evidence.commit_checks(self.repo, self.base, {"unit": {"argv": ["true"]}}, sandbox=DirectSandbox())
        (self.repo / "README.md").write_text("dirty\n")
        with self.assertRaises(ContractError):
            evidence.commit_checks(self.repo, self.output, {"unit": {"argv": ["true"]}}, sandbox=DirectSandbox())


class WiringTests(unittest.TestCase):
    """The merged-commit rerun and the docs use the sandboxed commands (D3S-154)."""
    def test_run_check_commands_are_read_only_and_on_the_sheet(self):
        from contract_master import __main__ as cli
        args = cli.parser().parse_args(["run-checks", "T", "W", "C"])
        self.assertEqual((args.target, args.workspace, args.commit), ("T", "W", "C"))
        self.assertFalse(hasattr(args, "lease"))
        self.assertIn("- `run-checks TARGET WORKSPACE COMMIT`", cli.syntax_sheet())

    def test_docs_say_checks_are_sandboxed_and_fail_closed(self):
        root = Path(__file__).resolve().parents[1]
        orca = " ".join((root / "docs/operations/orca.md").read_text().split())
        self.assertNotIn("runs unsandboxed", orca)
        self.assertIn("`Check sandbox unavailable` stops verification", orca)
        skill = " ".join((root / ".claude/skills/cm-completion/SKILL.md").read_text().split())
        self.assertIn("`run-checks TARGET WORKSPACE MERGED_COMMIT`", skill)
        self.assertIn("never the raw argv", skill)
        note = (root / "docs/knowledge/verification-sandbox.md").read_text()
        for term in ("bwrap", "proxy.sock", "Check sandbox unavailable", "refused:"):
            self.assertIn(term, note)


if __name__ == "__main__":
    unittest.main()
