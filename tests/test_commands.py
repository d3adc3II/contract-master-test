"""Every CLI command reaches its module with the right arguments; the modules' own tests cover what they do."""
import argparse
import collections
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import ANY

from contract_master import __main__ as cli
from contract_master import antigravity, codex_verify, readiness
from contract_master.contracts import ContractError
from contract_master.store import Store

Fake = collections.namedtuple("Fake", "name")  # stands for the fixture's fake of that name in CALLS


class OfType:
    """Equal to any value of one type, so a swapped argument does not match."""

    def __init__(self, kind):
        self.kind = kind

    def __eq__(self, other):
        return isinstance(other, self.kind)


class StoreAt:
    """Equal to any store of one database file."""

    def __init__(self, path):
        self.path = path

    def __eq__(self, other):
        return isinstance(other, Store) and other.path == self.path


GET, DATABASE = cli.github.gh_get, OfType(sqlite3.Connection)
REPORT, OUTPUT = {"file": "report"}, {"file": "verifier output"}
TASK = ("T", "TOKEN")
REPO = {"merge_gate_audited": True, "required_context": ["AGENTS.md"], "checks": {"unit": {"argv": ["true"]}},
        "governance_review": {"enabled": True, "authors": [{"login": "person", "type": "User"}],
                              "allowed_paths": ["docs"], "registry_fields": ["checks"], "checks": ["unit"]}}
REGISTRY = {"automation_enabled": True, "linear_workspace": "workspace", "reviewed_master_commits": ["REVIEWED"],
            "repositories": {"R": REPO}}
# command: (words after it, the call it must make, that call's arguments). FILE and OTHER are JSON files.
# No two rows share a call, so one fixture serves the whole table.
CALLS = {
    "doctor": ((), "readiness.report", (REGISTRY,)),
    "reconcile": ((), "intake.reconcile", ()),
    "flush": ((), "outbox.flush_all", (Fake("linear"),)),
    "flush-one": ((), "outbox.flush_one", (Fake("linear"),)),
    "recover-not-sent": (("FILE",), "outbox.recover_not_sent", (REPORT,)),
    "validate-issue": (("D3S-1",), "cli.validate_issue", (REGISTRY, "the issue")),
    "latest-handoff": (("D3S-1",), "cli.latest_handoff", ("the issue",)),
    "export-handoffs": ((), "manager.export_handoffs", ()),
    "intake": (("FILE",), "manager.intake", (REPORT,)),
    "show": (("T",), "manager.task", ("T",)),
    "tasks": (("--issue", "D3S-1"), "brief.task_rows", (DATABASE, "D3S-1")),
    "outbox-list": ((), "brief.outbox_rows", (DATABASE,)),
    "pin-context": ((*TASK, "FILE"), "manager.pin_context", (*TASK, REPORT)),
    "plan": ((*TASK, "FILE"), "manager.record_plan", (*TASK, REPORT)),
    "implementation": ((*TASK, "FILE"), "manager.implementation", (*TASK, REPORT)),
    "verify": ((*TASK, "FILE", "--verifier-output", "OTHER"), "manager.verify", (*TASK, REPORT, OUTPUT)),
    "draft-followup": ((*TASK, "--file", "FILE"), "manager.draft_followup", (*TASK, REPORT)),
    "handoff": ((*TASK, "FILE"), "manager.handoff", (*TASK, REPORT)),
    "orca-receipt": ((*TASK, "FILE"), "manager.record_orca_receipt", (*TASK, REPORT)),
    "prepare-dispatch": ((*TASK, "FILE"), "manager.prepare_dispatch", (*TASK, REPORT, False)),
    "observe-head": ((*TASK, "COMMIT"), "manager.observe_head", (*TASK, "COMMIT")),
    "confirm-merge": ((*TASK, "URL"), "manager.confirm_merge", (*TASK, GET, "URL")),
    "release": ((*TASK, "settled"), "manager.release", (*TASK, "settled")),
    "supersede": ((*TASK, "settled"), "manager.supersede", (*TASK, "settled")),
    "settle-external": ((*TASK, "FILE"), "manager.settle_external", (*TASK, REPORT, GET)),
    "antigravity-verify": (("C", "P", "S", "O"), "antigravity.run", ("C", "P", "S", "O")),
    "codex-verify": (("C", "P", "S", "O"), "codex_verify.run", ("C", "P", "S", "O")),
    "turn-start": (("--minutes", "5"), "lease.start", (5,)),
    "turn-claim": ((), "preflight.claim", (Fake("lease"), Path.home() / cli.preflight.HELD_RESULT)),
    "turn-renew": (("L", "--minutes", "5"), "lease.renew", ("L", 5)),
    "turn-end": (("L",), "lease.end", ("L",)),
    "turn-check": ((), "lease.check", ()),
    "turn-brief": ((), "brief.turn_brief", (Fake("store"), REGISTRY, Fake("orca"))),
    "preflight": (("--hold",), "preflight.run", (Fake("lease"), OfType(argparse.Namespace), True)),
    "review-refresh": ((), "governance.refresh", ()),
    "review-scan": ((), "governance.scan", (GET,)),
    "review-gap": ((), "governance.gaps", (GET,)),
    "review-list": ((), "governance.list", ()),
    "review-show": (("R#1",), "governance.get", ("R#1",)),
    "review-verify": (("R#1", "FILE"), "governance.verify", ("R#1", REPORT)),
}
# One row cannot show what these do, so each has its own test below.
OWN_TEST = {"claim", "bundle", "complete", "review-confirm", "open-pr", "codex-merge", "close-escalated-pr",
            "review-merge", "inspect-checkout", "review-inspect", "run-checks"}


class CommandFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.words = {}
        for word, content in (("FILE", REPORT), ("OTHER", OUTPUT), ("registry", REGISTRY)):
            path = self.root / (word + ".json")
            path.write_text(json.dumps(content))
            self.words[word] = str(path)
        # Specs keep each fake to the real names and signatures.
        opened = {"manager": (cli, "Manager"), "governance": (cli.governance, "Governance"), "outbox": (cli, "Outbox"),
                  "lease": (cli.turns, "TurnLease"), "intake": (cli, "Intake"), "orca": (cli, "Orca"),
                  "linear": (cli, "LinearTransport")}
        self.opened = {name: self.patch(*place) for name, place in opened.items()}
        self.fakes = {name: opener.return_value for name, opener in self.opened.items()}
        self.fakes.update(cli=cli, brief=cli.brief, preflight=cli.preflight, context=cli.context, evidence=cli.evidence,
                       antigravity=antigravity, codex_verify=codex_verify, readiness=readiness)
        for module, name in ((cli, "validate_issue"), (cli, "latest_handoff"), (cli.brief, "task_rows"),
                             (cli.brief, "outbox_rows"), (cli.brief, "turn_brief"), (cli.preflight, "run"),
                             (cli.preflight, "claim"), (cli.context, "build"), (cli.evidence, "inspect_checkout"),
                             (cli.evidence, "commit_checks"), (antigravity, "run"), (codex_verify, "run"),
                             (readiness, "report")):
            self.patch(module, name)
        self.manager, self.governance = self.fakes["manager"], self.fakes["governance"]
        self.manager.store = Store(self.root / "state.sqlite3")
        self.store = self.fakes["store"] = StoreAt(self.root / "state.sqlite3")
        self.governance.registry = REGISTRY
        self.fakes["orca"].issue.return_value = "the issue"
        self.task = {"phase": "verifying", "output_commit": "HEAD", "branch": "task/one",
                     "issue": {"repo_id": "R", "base_commit": "BASE", "allowed_scope": ["src"],
                               "required_checks": ["unit"]},
                     "policy": {"checks": {"unit": {"argv": ["true"]}, "other": {"argv": ["false"]}}}}
        self.manager.task.return_value = self.task

    def patch(self, target, name):
        patcher = mock.patch.object(target, name, autospec=True)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def run_command(self, command, *words):
        lease = ["--lease", "L"] if cli.COMMAND_RECORDS[command].lease else []
        return cli.run(cli.parser().parse_args(
            ["--registry", self.words["registry"], "--database", str(self.root / "state.sqlite3"), command,
             *(self.words.get(word, word) for word in words), *lease]))

    def called(self, target):
        place, name = target.split(".")
        return getattr(self.fakes[place], name)


class WiringTests(CommandFixture):
    def test_every_command_has_a_test_here(self):
        self.assertEqual(set(CALLS) | OWN_TEST, set(cli.COMMAND_RECORDS))
        self.assertFalse(set(CALLS) & OWN_TEST)

    def test_each_command_makes_its_call_and_returns_the_result(self):
        for command, (words, target, arguments) in CALLS.items():
            with self.subTest(command=command):
                result = self.run_command(command, *words)
                expected = [self.fakes[value.name] if isinstance(value, Fake) else value for value in arguments]
                self.called(target).assert_called_once_with(*expected)
                self.assertIs(result, self.called(target).return_value)

    def test_each_module_is_opened_with_this_database_registry_and_lease(self):
        checkout = self.patch(cli.governance, "Checkout")
        self.run_command("plan", *TASK, "FILE")
        self.opened["manager"].assert_called_once_with(str(self.root / "state.sqlite3"), REGISTRY, lease="L")
        self.run_command("review-scan")
        self.opened["governance"].assert_called_once_with(self.store, REGISTRY, lease="L",
                                                          checkout=checkout.return_value)
        checkout.assert_called_once_with(cli.ROOT, self.words["registry"])
        self.run_command("turn-check")
        self.opened["lease"].assert_called_once_with(self.store)
        self.run_command("flush")
        self.opened["outbox"].assert_called_once_with(self.manager.store)

    def test_linear_is_read_and_written_in_the_registered_workspace(self):
        orca = self.fakes["orca"]
        self.run_command("flush")
        self.opened["linear"].assert_called_once_with(orca, "workspace")
        self.run_command("validate-issue", "D3S-1")
        orca.issue.assert_called_once_with("D3S-1", "workspace")
        self.run_command("reconcile")
        self.opened["intake"].assert_called_once_with(self.manager, orca, "workspace")


class CommandTests(CommandFixture):
    def test_claim_names_the_token(self):
        result = self.run_command("claim", "T", "owner", "/workspace", "task/one")
        self.manager.claim.assert_called_once_with("T", "owner", "/workspace", "task/one")
        self.assertEqual(result, {"token": self.manager.claim.return_value})

    def test_preflight_steps_use_the_lease_that_preflight_holds(self):
        checkout, orca = self.patch(cli.governance, "Checkout"), self.fakes["orca"]
        self.run_command("preflight")
        steps = cli.preflight.run.call_args.args[1]
        steps.brief()
        cli.brief.turn_brief.assert_called_once_with(self.store, REGISTRY, orca)
        self.patch(cli, "summarize_reconcile")
        steps.reconcile("HELD")
        self.opened["manager"].assert_called_once_with(str(self.root / "state.sqlite3"), REGISTRY, lease="HELD")
        self.opened["intake"].assert_called_once_with(self.manager, orca, "workspace")
        cli.summarize_reconcile.assert_called_once_with(self.fakes["intake"].reconcile.return_value)
        for step in (steps.refresh, steps.gap, steps.scan):
            step("HELD")
        # One engine for the three steps: a refresh reloads its registry for the scan.
        self.opened["governance"].assert_called_once_with(self.store, REGISTRY, lease="HELD",
                                                          checkout=checkout.return_value)
        self.governance.refresh.assert_called_once_with()
        self.governance.gaps.assert_called_once_with(GET)
        self.governance.scan.assert_called_once_with(GET)
        self.governance.list.return_value = []
        self.assertEqual(steps.reviews(), {"rows": [], "closed": {}})
        self.opened["governance"].assert_called_with(self.store, REGISTRY)
        self.assertIs(steps.outbox(), cli.brief.outbox_rows.return_value)
        cli.brief.outbox_rows.assert_called_once_with(DATABASE)

    def test_doctor_opens_the_database_too(self):
        self.run_command("doctor")
        self.opened["manager"].assert_called_once()

    def test_reconcile_and_review_list_are_shortened_only_on_request(self):
        for command, target, shorten in (("reconcile", "intake.reconcile", "summarize_reconcile"),
                                         ("review-list", "governance.list", "summarize_reviews")):
            with self.subTest(command=command):
                short, full = self.patch(cli, shorten), self.called(target).return_value
                self.assertIs(self.run_command(command), full)
                short.assert_not_called()
                self.assertIs(self.run_command(command, "--summary"), short.return_value)
                short.assert_called_once_with(full)

    def test_bundle_holds_the_required_documents_of_every_repository(self):
        other = dict(REPO, required_context=["docs/guide.md", "AGENTS.md"])
        Path(self.words["registry"]).write_text(json.dumps(dict(REGISTRY, repositories={"other": other, "R": REPO})))
        result = self.run_command("bundle", "COMMIT", "--destination", "D")
        self.assertIs(result, cli.context.build.return_value)
        cli.context.build.assert_called_once_with(cli.ROOT, "COMMIT", ["AGENTS.md", "docs/guide.md"], "D", ["REVIEWED"])

    def test_completion_without_a_workspace_has_no_trees(self):
        read_ancestry = self.patch(cli.followup, "read_ancestry")
        result = self.run_command("complete", *TASK, "FILE")
        self.assertIs(result, self.manager.complete.return_value)
        self.manager.complete.assert_called_once_with(*TASK, REPORT, trees=None, ancestry=read_ancestry.return_value)
        result = self.run_command("review-confirm", "R#1", "FILE")
        self.assertIs(result, self.governance.confirm.return_value)
        self.governance.confirm.assert_called_once_with("R#1", REPORT, trees=None)

    def test_a_live_dispatch_is_asked_for(self):
        result = self.run_command("prepare-dispatch", *TASK, "FILE", "--live")
        self.assertIs(result, self.manager.prepare_dispatch.return_value)
        self.manager.prepare_dispatch.assert_called_once_with(*TASK, REPORT, True)

    def test_github_writes_only_with_live_and_as_the_right_app(self):
        self.patch(cli.github_app, "problems").return_value = []
        client = self.patch(cli.github_app, "RepoApp")
        self.patch(cli.followup, "escalated_repo").return_value = (self.task, "R")
        app = client.return_value
        for command, role, write, arguments in (
                ("open-pr", "pr", self.manager.open_pr, (*TASK, app)),
                ("close-escalated-pr", "pr", self.manager.close_escalated_pr, (*TASK, app)),
                ("codex-merge", "merge", self.manager.codex_merge, (*TASK, app, GET))):
            with self.subTest(command=command):
                client.reset_mock()
                self.assertTrue(self.run_command(command, *TASK)["dry_run"])
                client.assert_not_called()
                write.assert_not_called()
                self.assertIs(self.run_command(command, *TASK, "--live"), write.return_value)
                client.assert_called_once_with(REPO, role)
                write.assert_called_once_with(*arguments)

    def test_review_merge_writes_only_with_live_and_opens_the_merge_app(self):
        client = self.patch(cli.github_app, "RepoApp")
        self.governance.get.return_value = {"repo": "R", "phase": "awaiting_merge", "head_sha": "HEAD"}
        self.assertTrue(self.run_command("review-merge", "R#1")["dry_run"])
        self.governance.merge.assert_not_called()
        result = self.run_command("review-merge", "R#1", "--live")
        self.assertIs(result, self.governance.merge.return_value)
        self.governance.merge.assert_called_once_with("R#1", ANY, GET)
        self.governance.merge.call_args.args[1](REPO)
        client.assert_called_once_with(REPO, "merge")

    def test_a_task_checkout_is_checked_against_its_own_scope_and_required_checks(self):
        required = {"unit": {"argv": ["true"]}}
        result = self.run_command("inspect-checkout", "T", "/workspace", "COMMIT")
        self.assertIs(result, cli.evidence.inspect_checkout.return_value)
        cli.evidence.inspect_checkout.assert_called_once_with("/workspace", "BASE", "COMMIT", ["src"], required)
        result = self.run_command("run-checks", "T", "/workspace", "COMMIT")
        self.assertIs(result, cli.evidence.commit_checks.return_value)
        cli.evidence.commit_checks.assert_called_once_with("/workspace", "COMMIT", required)

    def test_a_governance_key_runs_the_checks_of_its_record(self):
        self.governance.get.return_value = {"checks": {"recorded": {"argv": ["true"]}}}
        result = self.run_command("run-checks", "R#1", "/workspace", "COMMIT")
        self.assertIs(result, cli.evidence.commit_checks.return_value)
        self.opened["governance"].assert_called_once_with(self.store, REGISTRY)
        cli.evidence.commit_checks.assert_called_once_with("/workspace", "COMMIT", {"recorded": {"argv": ["true"]}})

    def test_an_unknown_governance_record_is_refused(self):
        self.governance.get.return_value = None
        for command, words in (("review-show", ()), ("review-inspect", ("/workspace",)), ("review-merge", ()),
                               ("review-merge", ("--live",)), ("run-checks", ("/workspace", "COMMIT"))):
            with self.subTest(command=command, words=words):
                with self.assertRaisesRegex(ContractError, "Unknown governance record"):
                    self.run_command(command, "R#1", *words)

    def test_a_review_checkout_is_compared_with_the_merge_base(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Fixture", "-c",
                                   "user.email=fixture@example.invalid", *args],
                                  check=True, capture_output=True, text=True).stdout.strip()

        def commit(message):
            git("commit", "-q", "--allow-empty", "-m", message)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        branched = commit("Where the PR branched")
        base = commit("Base branch moved on")
        git("checkout", "-q", "--detach", branched)
        head = commit("PR head")
        self.governance.get.return_value = {"repo": "R", "base_sha": base, "head_sha": head, "checks": {"unit": {}}}
        result = self.run_command("review-inspect", "R#1", str(self.root))
        self.assertIs(result, cli.evidence.inspect_checkout.return_value)
        self.opened["governance"].assert_called_once_with(self.store, REGISTRY)
        cli.evidence.inspect_checkout.assert_called_once_with(self.root, branched, head, ["docs"], {"unit": {}})
        git("checkout", "-q", "--detach", base)
        with self.assertRaisesRegex(ContractError, "Workspace HEAD differs"):
            self.run_command("review-inspect", "R#1", str(self.root))


if __name__ == "__main__":
    unittest.main()
