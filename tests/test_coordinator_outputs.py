"""Bounded, read-only coordinator outputs (docs/plans/coordinator-token-reduction.md, Phase 2)."""
import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from contract_master import __main__ as cli
from contract_master.adapters import latest_handoff
from contract_master.contracts import ProviderError, ROOT
from contract_master.store import Store


def comment(cid, created, body):
    return {"id": cid, "createdAt": created, "body": body}


class LatestHandoffTests(unittest.TestCase):
    def full(self, comments):
        return {"issue": {"identifier": "D3S-1"}, "comments": comments}

    def test_returns_the_newest_handoff_even_behind_newer_comments(self):
        result = latest_handoff(self.full([
            comment("c1", "2026-12-01T00:00:00Z", "HANDOFF\n{\"old\": true}"),
            comment("c2", "2026-12-03T00:00:00Z", "## HANDOFF\nnewest"),
            comment("c3", "2026-12-04T00:00:00Z", "TRIAGE: eligible"),
            comment("c4", "2026-12-05T00:00:00Z", "CodeRabbit review"),
            comment("c5", "2026-12-02T00:00:00Z", "HANDOFF\nmiddle"),
        ]))
        self.assertEqual(result["issue"], "D3S-1")
        self.assertEqual(result["comment_count"], 5)
        self.assertEqual(result["handoff"]["id"], "c2")
        self.assertEqual(result["handoff"]["body"], "## HANDOFF\nnewest")

    def test_reports_verified_absence(self):
        result = latest_handoff(self.full([comment("c1", "2026-12-01T00:00:00Z", "a note about the HANDOFF")]))
        self.assertIsNone(result["handoff"])
        self.assertEqual(result["comment_count"], 1)

    def test_fails_closed_on_unreadable_comments(self):
        for comments in (None, [{"id": "c1", "body": "HANDOFF\nx"}], [{"id": "c1", "createdAt": "x"}]):
            with self.subTest(comments=comments):
                with self.assertRaises(ProviderError):
                    latest_handoff(self.full(comments))


class ReadOnlyCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.registry = self.dir / "registry.json"
        self.registry.write_text(json.dumps({"linear_workspace": "ws", "repositories": {}}))
        self.database = self.dir / "state.sqlite3"
        store = Store(self.database)
        task = {"id": "task-1", "issue": {"identifier": "D3S-9", "issue_id": "i9"}, "phase": "verifying",
                "attempt": 1, "blocked": None, "needs_replan": False, "output_commit": "a" * 40,
                "workspace": "/w", "branch": "task/1", "policy": {"checks": {"unit": {"argv": ["big"]}}}}
        with store.transaction() as db:
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?)", ("task-1", "i9", "r1", 1, json.dumps(task)))
            db.execute("INSERT INTO ownership VALUES(?,?,?,?)", ("/w", "task-1", "secret-token", "orca"))
            Store.enqueue(db, "k1", "D3S-9", {"kind": "comment", "body": "HANDOFF\n" + "x" * 2000})
            Store.enqueue(db, "k2", "D3S-9", {"kind": "status", "state": "In Review"})
            db.execute("UPDATE outbox SET status='delivered' WHERE key='k2'")

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-m", "contract_master", "--registry", str(self.registry),
                               "--database", str(self.database), *args],
                              cwd=str(ROOT), capture_output=True, text=True, timeout=60)

    def test_tasks_lists_compact_rows_without_tokens_or_policy(self):
        run = self.run_cli("tasks")
        self.assertEqual(run.returncode, 0, run.stderr)
        rows = json.loads(run.stdout)["result"]
        self.assertEqual(rows, [{"id": "task-1", "issue": "D3S-9", "active": True, "phase": "verifying",
                                 "attempt": 1, "blocked": None, "needs_replan": False,
                                 "output_commit": "a" * 40, "workspace": "/w", "branch": "task/1"}])
        self.assertNotIn("secret-token", run.stdout)
        self.assertNotIn("argv", run.stdout)
        self.assertEqual(json.loads(self.run_cli("tasks", "--issue", "D3S-8").stdout)["result"], [])

    def test_outbox_list_shows_undelivered_entries_with_short_bodies(self):
        run = self.run_cli("outbox-list")
        self.assertEqual(run.returncode, 0, run.stderr)
        rows = json.loads(run.stdout)["result"]
        self.assertEqual([row["key"] for row in rows], ["k1"])
        self.assertEqual(rows[0]["status"], "pending")
        self.assertEqual(rows[0]["kind"], "comment")
        self.assertLessEqual(len(rows[0]["body"]), 200)

    def test_read_only_commands_take_no_lease(self):
        for words in (["tasks"], ["outbox-list"], ["latest-handoff", "D3S-1"]):
            with self.subTest(command=words[0]):
                self.assertFalse(hasattr(cli.parser().parse_args(words), "lease"))


class ReviewListSummaryTests(unittest.TestCase):
    """D3S-186: `review-list --summary` gives one short row per open governance record."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.registry = self.dir / "registry.json"
        self.registry.write_text(json.dumps({"linear_workspace": "ws", "repositories": {}}))
        self.database = self.dir / "state.sqlite3"
        store = Store(self.database)
        bulky = {"history": [{"event": "x" * 500}] * 20, "files": ["f" * 100] * 50, "criteria": ["c" * 200] * 10}
        with store.transaction() as db:
            for number, phase in enumerate(("verifying", "awaiting_merge", "merged", "done", "done", "escalated",
                                            "closed"), 1):
                key = "d3hl/contract-master#" + str(number)
                record = {"key": key, "phase": phase, "head_sha": str(number) * 40, "reason": "r" + str(number),
                          "url": "https://github.com/d3hl/contract-master/pull/" + str(number), **bulky}
                db.execute("INSERT INTO pr_reviews(key,data) VALUES(?,?)", (key, json.dumps(record)))

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-m", "contract_master", "--registry", str(self.registry),
                               "--database", str(self.database), *args],
                              cwd=str(ROOT), capture_output=True, text=True, timeout=60)

    def test_rows_carry_only_the_summary_fields_and_closed_records_are_counted(self):
        run = self.run_cli("review-list", "--summary")
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)["result"]
        self.assertEqual([row["phase"] for row in result["rows"]], ["verifying", "awaiting_merge", "merged"])
        self.assertEqual(result["rows"][0], {"key": "d3hl/contract-master#1", "phase": "verifying",
                                             "head_sha": "1" * 12, "reason": "r1",
                                             "url": "https://github.com/d3hl/contract-master/pull/1"})
        self.assertEqual(result["closed"], {"done": 2, "escalated": 1, "closed": 1})
        self.assertLess(len(run.stdout), 2000)

    def test_plain_review_list_still_returns_full_records(self):
        result = json.loads(self.run_cli("review-list").stdout)["result"]
        self.assertEqual(len(result), 7)
        self.assertIn("history", result[0])

    def test_summary_flag_is_review_list_only(self):
        self.assertTrue(cli.parser().parse_args(["review-list", "--summary"]).summary)
        self.assertFalse(cli.parser().parse_args(["review-list"]).summary)
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr"):
            cli.parser().parse_args(["review-show", "K", "--summary"])


class SyntaxSheetTests(unittest.TestCase):
    """The sheet is all the coordinator sees of the parser, so it must leave nothing out."""

    def setUp(self):
        leased, unleased = cli.syntax_sheet().split("Take no `--lease`:\n")
        self.assertTrue(leased.startswith("Need `--lease LEASE`:\n"))
        self.leased, self.unleased = self.lines(leased), self.lines(unleased)

    @staticmethod
    def lines(text):
        return {line.strip("- `").split()[0]: line.strip("- `")
                for line in text.splitlines() if line.startswith("- `")}

    @staticmethod
    def subparsers():
        actions = cli.parser()._actions
        return next(action for action in actions if isinstance(action, argparse._SubParsersAction)).choices

    def test_every_sheet_line_parses_with_its_options(self):
        for leased, lines in ((True, self.leased), (False, self.unleased)):
            for name, line in lines.items():
                words = ["5" if word == "N" else word for word in line.replace("[", "").replace("]", "").split()]
                with self.subTest(line=line):
                    args = cli.parser().parse_args(words + (["--lease", "L"] if leased else []))
                    self.assertEqual(args.command, name)

    def test_the_sheet_names_every_command_option_and_lease_need(self):
        self.assertEqual({**self.leased, **self.unleased}.keys(), self.subparsers().keys())
        for name, command in self.subparsers().items():
            options = {flag: action.required for action in command._actions
                       for flag in action.option_strings if flag not in ("-h", "--help")}
            with self.subTest(command=name):
                self.assertEqual("--lease" in options, name in self.leased)
                line = {**self.unleased, **self.leased}[name]
                for flag, required in options.items():
                    if flag != "--lease":
                        self.assertIn((" " if required else " [") + flag, line)

    def test_a_command_record_must_state_its_lease_need(self):
        with self.assertRaises(TypeError) as caught:
            cli.Command("new-command", ("task",), handler=lambda call: None)
        self.assertIn("lease", str(caught.exception))


class ReconcileSummaryTests(unittest.TestCase):
    OUTCOMES = [
        {"queued": True, "issue": "D3S-1", "task_id": "task-1"},
        {"queued": False, "issue": "D3S-2", "reason": "Awaiting approval: remove the needs-approval label"},
        {"queued": False, "issue": "D3S-3", "reason": "Awaiting approval: remove the needs-approval label"},
        {"queued": False, "issue": "D3S-4", "reason": "Provider read failed: x", "retry": True},
        {"queued": False, "issue": "D3S-5", "task_id": "task-5", "reason": "Existing execution"},
        {"queued": False, "issue": "D3S-6", "reason": "Settled in Linear: y"},
        # Reconcile reaches a stored task twice: once from the listing, once from reconsider.
        {"queued": False, "issue": "D3S-7", "task_id": "task-7", "reason": "Revision already accounted for"},
        {"queued": False, "issue": "D3S-8", "task_id": "task-8", "reason": "Revision already accounted for"},
        {"queued": False, "issue": "D3S-7", "task_id": "task-7", "reason": "Revision already accounted for"},
    ]

    def test_summary_keeps_every_outcome_and_writes_the_full_output_privately(self):
        summary = cli.summarize_reconcile(self.OUTCOMES)
        try:
            path = Path(summary["full_output"])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(path.read_text()), self.OUTCOMES)
            self.assertTrue(str(path).startswith(tempfile.gettempdir()))
        finally:
            os.unlink(summary["full_output"])
        self.assertEqual(summary["total"], 9)
        self.assertEqual(summary["queued"], ["D3S-1 task-1"])
        self.assertEqual(summary["retry"], ["D3S-4"])
        self.assertEqual(summary["unqueued"]["Awaiting approval: remove the needs-approval label"],
                         ["D3S-2", "D3S-3"])
        self.assertEqual(summary["unqueued"]["Existing execution"], ["D3S-5"])
        self.assertEqual(summary["unqueued"]["Settled in Linear: y"], ["D3S-6"])
        self.assertEqual(summary["unqueued"]["Revision already accounted for"], ["D3S-7", "D3S-8"])
        names = [name for names in summary["unqueued"].values() for name in names]
        self.assertNotIn("(unnamed)", names)
        for reason, group in summary["unqueued"].items():
            self.assertEqual(len(group), len(set(group)), reason)
        listed = {outcome["issue"] for outcome in self.OUTCOMES}
        self.assertEqual({name.split()[0] for name in summary["queued"] + names}, listed)

    def test_an_outcome_without_issue_falls_back_to_its_task(self):
        summary = cli.summarize_reconcile([{"queued": False, "task_id": "task-9", "reason": "r"}])
        os.unlink(summary["full_output"])
        self.assertEqual(summary["unqueued"], {"r": ["task-9"]})

    def test_a_failed_summary_file_still_returns_every_outcome(self):
        def refuse(*args, **kwargs):
            raise OSError("no space")
        with unittest.mock.patch.object(cli.tempfile, "mkstemp", refuse):
            result = cli.summarize_reconcile(self.OUTCOMES)
        self.assertEqual(result, {"summary_failed": "no space", "outcomes": self.OUTCOMES})

    def test_reconcile_takes_a_summary_flag(self):
        args = cli.parser().parse_args(["reconcile", "--lease", "L", "--summary"])
        self.assertTrue(args.summary)
        self.assertFalse(cli.parser().parse_args(["reconcile", "--lease", "L"]).summary)


if __name__ == "__main__":
    unittest.main()
