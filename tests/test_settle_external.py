import unittest
from unittest import mock

import json

from contract_master.contracts import ContractError, ProviderError
from contract_master import github
from support import B, C, FakeApp, WorkflowFixture

REPO = "https://github.com/example/repo"
PULL = "repos/example/repo/pulls/12"
ISSUE = "repos/example/repo/issues/12"


def pull_payload(**changes):
    payload = {"number": 12, "state": "closed", "merged": True, "base": {"ref": "main"}, "merged_by": {"login": "d3adc3II", "type": "User"},
               "head": {"sha": B}, "merge_commit_sha": C, "closed_at": "2026-12-05T10:00:00Z"}
    payload.update(changes)
    return payload


class PullFactsTests(unittest.TestCase):
    def facts(self, paths):
        requested = []

        def api(path):
            requested.append(path)
            return paths[path]
        return github.RepoReads(REPO, api).pull_facts(12), requested

    def test_merged_pull_facts(self):
        facts, _ = self.facts({PULL: pull_payload(), ISSUE: {"closed_by": {"login": "d3adc3II"}}})
        self.assertEqual(facts, {"state": "closed", "merged": True, "merged_by": "d3adc3II", "closed_by": "d3adc3II",
                                 "head_sha": B, "merge_commit_sha": C, "closed_at": "2026-12-05T10:00:00Z"})

    def test_closed_unmerged_pull_reads_closed_by(self):
        facts, _ = self.facts({PULL: pull_payload(merged=False, merged_by=None, merge_commit_sha=None),
                               ISSUE: {"closed_by": {"login": "person"}}})
        self.assertIsNone(facts["merged_by"])
        self.assertFalse(facts["merged"])
        self.assertEqual(facts["closed_by"], "person")

    def test_open_pull_skips_issue_read(self):
        facts, requested = self.facts({PULL: pull_payload(state="open", merged=False, merged_by=None, closed_at=None)})
        self.assertIsNone(facts["closed_by"])
        self.assertEqual(requested, [PULL])


class SettleExternalTests(WorkflowFixture):
    def close_issue(self):
        return self.manager.intake(dict(self.issue, status="done", updated_at="2026-10-26T00:00:00.000Z"))

    def awaiting(self):
        self.start(); self.implement()
        self.app = FakeApp()
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.manager.verify(self.task_id, self.token, self.verification())
        self.app.pulls[1].update(merged=True, state="closed", merged_by={"login": "person", "type": "User"},
                                 merge_commit_sha=C, closed_by="person")
        self.close_issue()

    def evidence(self, **changes):
        evidence = {"task_id": self.task_id, "pr_url": "https://github.com/example/repo/pull/1", "state": "merged",
                    "actor": "person", "head_sha": B, "reason": "Merged by hand after the 405 race"}
        evidence.update(changes)
        return evidence

    def settle(self, evidence=None, reader=None):
        return self.manager.settle_external(self.task_id, self.token, evidence or self.evidence(),
                                            reader or self.app.get)

    def outbox(self):
        with self.manager.store.transaction(write=False) as db:
            return [(r[0], json.loads(r[1])) for r in db.execute("SELECT key, payload FROM outbox ORDER BY key")]

    def owned(self):
        with self.manager.store.transaction(write=False) as db:
            return db.execute("SELECT COUNT(*) FROM ownership WHERE task=?", (self.task_id,)).fetchone()[0]

    def active(self):
        with self.manager.store.transaction(write=False) as db:
            return db.execute("SELECT active FROM tasks WHERE id=?", (self.task_id,)).fetchone()[0]

    def test_settles_task_whose_pr_a_person_merged(self):
        self.awaiting()
        before = self.outbox()
        record = self.settle()
        task = self.manager.task(self.task_id)
        self.assertEqual(task["phase"], "superseded")
        self.assertEqual(self.active(), 0)
        self.assertEqual(self.owned(), 0)
        self.assertEqual(task["external_settlement"], record)
        self.assertEqual(record["github"]["merge_commit_sha"], C)
        self.assertEqual(record["evidence"], self.evidence())
        added = [entry for entry in self.outbox() if entry not in before]
        self.assertEqual([key for key, _ in added], [self.task_id + ":external"])
        self.assertEqual(added[0][1]["kind"], "comment")
        self.assertTrue(added[0][1]["body"].startswith("SETTLED OUTSIDE CONTRACT MASTER"))
        self.assertEqual(len(added), 1)  # the comment only: no status, no Done

    def test_settled_task_cannot_reach_done(self):
        self.awaiting()
        self.settle()
        with self.assertRaises(ContractError):
            self.manager.complete(self.task_id, self.token, self.completion(confirm=False))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "superseded")
        self.assertFalse([p for _, p in self.outbox() if p.get("state") == "Done"])

    def test_settles_planning_task_on_another_pr(self):
        self.start()
        self.app = FakeApp()
        self.app.pulls[15] = {"number": 15, "state": "closed", "merged": True, "head": {"sha": C},
                              "merged_by": {"login": "d3hl-codex[bot]", "type": "Bot"}, "merge_commit_sha": B}
        self.close_issue()
        self.settle(self.evidence(pr_url="https://github.com/example/repo/pull/15", actor="d3hl-codex[bot]", head_sha=C))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "superseded")

    def test_reconcile_after_settling_reports_accounted_for(self):
        self.awaiting()
        self.settle()
        result = self.manager.intake(dict(self.issue, status="done", updated_at="2026-10-27T00:00:00.000Z"))
        self.assertEqual((result["queued"], result["reason"]), (False, "Revision already accounted for"))

    def test_closed_pr_settles_with_closer(self):
        self.awaiting()
        self.app.pulls[1].update(merged=False, merged_by=None, merge_commit_sha=None)
        record = self.settle(self.evidence(state="closed"))
        self.assertEqual(record["github"]["closed_by"], "person")
        self.assertEqual(self.manager.task(self.task_id)["phase"], "superseded")

    def test_refusals_write_nothing(self):
        self.awaiting()
        evidence = self.evidence()
        merged = dict(self.app.pulls[1])
        missing = dict(evidence); del missing["reason"]
        cases = {
            "other task": (self.evidence(task_id="task-other"), {}),
            "missing key": (missing, {}),
            "extra key": (self.evidence(extra="x"), {}),
            "empty reason": (self.evidence(reason=""), {}),
            "unknown state": (self.evidence(state="abandoned"), {}),
            "short head": (self.evidence(head_sha="b" * 7), {}),
            "other repository": (self.evidence(pr_url="https://github.com/other/repo/pull/1"), {}),
            "trailing slash": (self.evidence(pr_url="https://github.com/example/repo/pull/1/"), {}),
            "not the task PR": (self.evidence(pr_url="https://github.com/example/repo/pull/2"), {}),
            "actor differs": (self.evidence(actor="someone"), {}),
            "head differs": (self.evidence(head_sha=C), {}),
            "merged claimed, closed unmerged": (evidence, {"merged": False, "merged_by": None}),
            "closed claimed, merged": (self.evidence(state="closed"), {}),
            "still open": (evidence, {"state": "open", "merged": False}),
            "merger unknown": (evidence, {"merged_by": None}),
        }
        self.app.pulls[2] = dict(merged, number=2)
        for name, (case, pull) in cases.items():
            with self.subTest(name):
                self.app.pulls[1] = dict(merged, **pull)
                before = self.outbox()
                with self.assertRaises(ContractError):
                    self.settle(case)
                self.assertEqual(self.manager.task(self.task_id)["phase"], "awaiting_review")
                self.assertEqual(self.outbox(), before)
                self.assertEqual(self.owned(), 1)

    def test_refuses_while_the_issue_is_open(self):
        self.start(); self.implement()
        self.app = FakeApp()
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.manager.verify(self.task_id, self.token, self.verification())
        self.app.pulls[1].update(merged=True, state="closed", merged_by={"login": "person", "type": "User"})
        with self.assertRaises(ContractError):
            self.settle()
        self.assertEqual(self.manager.task(self.task_id)["phase"], "awaiting_review")

    def test_refuses_while_implementing(self):
        self.start()
        self.manager.prepare_dispatch(self.task_id, self.token, self.runner)
        self.app = FakeApp()
        self.close_issue()
        with self.assertRaises(ContractError) as caught:
            self.settle()
        self.assertIn("Invalid phase", str(caught.exception))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "implementing")

    def test_refusal_after_the_read_writes_nothing(self):
        self.awaiting()
        manager, task_id = self.manager, self.task_id

        def takeover(path):
            with manager.store.transaction() as db:
                db.execute("DELETE FROM ownership WHERE task=?", (task_id,))
            return self.app.get(path)
        before = self.outbox()
        with self.assertRaises(ContractError):
            self.settle(reader=takeover)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "awaiting_review")
        self.assertEqual(self.outbox(), before)

    def test_unreadable_pull_settles_nothing(self):
        self.awaiting()
        self.app.pulls[1]["head"] = None
        before = self.outbox()
        with self.assertRaisesRegex(ProviderError, "unreadable"):
            self.settle()
        self.assertEqual(self.manager.task(self.task_id)["phase"], "awaiting_review")
        self.assertEqual(self.outbox(), before)

    def test_second_run_refuses(self):
        self.awaiting()
        self.settle()
        before = self.outbox()
        with self.assertRaises(ContractError):
            self.settle()
        self.assertEqual(self.outbox(), before)

    def test_requires_turn_lease(self):
        from contract_master.manager import Manager
        self.awaiting()
        unleased = Manager(self.database, self.registry)
        with self.assertRaises(ContractError):
            unleased.settle_external(self.task_id, self.token, self.evidence(), self.app.get)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "awaiting_review")


class CliTests(WorkflowFixture):
    def test_cli_requires_lease(self):
        from contract_master.__main__ import parser
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            parser().parse_args(["settle-external", "task-x", "token", "evidence.json"])

    def test_cli_settles_with_reader(self):
        from contract_master.__main__ import parser, run
        self.start(); self.implement()
        app = FakeApp()
        self.manager.open_pr(self.task_id, self.token, app)
        self.manager.verify(self.task_id, self.token, self.verification())
        self.manager.intake(dict(self.issue, status="done", updated_at="2026-10-26T00:00:00.000Z"))
        registry, evidence = self.root / "registry.json", self.root / "evidence.json"
        registry.write_text(json.dumps(self.registry))
        evidence.write_text(json.dumps({"task_id": self.task_id, "pr_url": "https://github.com/example/repo/pull/1",
                                        "state": "merged", "actor": "person", "head_sha": B, "reason": "Merged by hand"}))
        facts = {"state": "closed", "merged": True, "merged_by": "person", "closed_by": "person", "head_sha": B,
                 "merge_commit_sha": C, "closed_at": "2026-12-05T10:00:00Z"}
        args = parser().parse_args(["--registry", str(registry), "--database", str(self.database), "settle-external",
                                    self.task_id, self.token, str(evidence), "--lease", self.lease])
        with mock.patch.object(github.RepoReads, "pull_facts", return_value=facts) as read:
            self.assertEqual(run(args)["github"]["merged_by"], "person")
        read.assert_called_once_with(1)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "superseded")


if __name__ == "__main__":
    unittest.main()
