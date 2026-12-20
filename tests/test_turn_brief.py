"""turn-brief: one read-only start-of-turn summary (docs/plans/coordinator-token-reduction.md, Phase 3)."""
import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from contract_master import __main__ as cli
from contract_master.brief import turn_brief
from contract_master.contracts import ProviderError
from contract_master.store import Store


def task(task_id, identifier, phase):
    return {"id": task_id, "issue": {"identifier": identifier, "issue_id": "i-" + identifier}, "phase": phase,
            "attempt": 1, "blocked": None, "needs_replan": False, "output_commit": None,
            "workspace": "/w/" + task_id, "branch": "task/" + task_id, "policy": {"checks": {"x": {"argv": ["a"]}}}}


class FakeOrca:
    def __init__(self, comments=None, fail=()):
        self.comments, self.fail, self.reads = comments or {}, set(fail), []

    def issue(self, identifier, workspace):
        self.reads.append(identifier)
        if identifier in self.fail:
            raise ProviderError("Required issue context is truncated")
        return {"issue": {"identifier": identifier}, "comments": self.comments.get(identifier, [])}


class TurnBriefTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.store = Store(self.dir / "state.sqlite3")
        self.spool = self.dir / "spool"
        records = [{"key": "a/b#1", "phase": "merged", "head_sha": "h1", "url": "u1", "reason": None,
                    "checks": {"unit": {"argv": ["big"]}}},
                   {"key": "a/b#2", "phase": "closed", "head_sha": "h2", "url": "u2", "reason": None},
                   {"key": "a/b#3", "phase": "verifying", "head_sha": "h3", "url": "u3", "reason": None}]
        with self.store.transaction() as db:
            for item in (task("t1", "D3S-1", "verifying"), task("t2", "D3S-2", "done"),
                         task("t3", "D3S-3", "planning")):
                db.execute("INSERT INTO tasks VALUES(?,?,?,?,?)",
                           (item["id"], item["issue"]["issue_id"], "r", int(item["phase"] != "done"),
                            json.dumps(item)))
            db.execute("INSERT INTO ownership VALUES(?,?,?,?)", ("/w/t1", "t1", "secret-token", "orca"))
            Store.enqueue(db, "k1", "D3S-1", {"kind": "comment", "body": "TRIAGE: x"})
            for record in records:
                db.execute("INSERT INTO pr_reviews VALUES(?,?)", (record["key"], json.dumps(record)))
        (self.dir / "handoffs").mkdir()
        (self.dir / "handoffs/t1.json").write_text("{}")

    def tearDown(self):
        self.temp.cleanup()

    def brief(self, orca):
        return turn_brief(self.store, {"linear_workspace": "ws"}, orca, self.spool)

    def test_brief_lists_open_work_without_tokens_or_policy(self):
        orca = FakeOrca({"D3S-1": [{"id": "c1", "createdAt": "2026-12-01T00:00:00Z", "body": "HANDOFF\nx"}]})
        brief = self.brief(orca)
        self.assertTrue(brief["complete"])
        self.assertEqual([row["id"] for row in brief["tasks"]], ["t1", "t3"])
        self.assertEqual([row["key"] for row in brief["reviews"]], ["a/b#1", "a/b#3"])
        self.assertEqual(brief["reviews"][0], {"key": "a/b#1", "phase": "merged", "head_sha": "h1",
                                               "url": "u1", "reason": None})
        self.assertEqual([row["key"] for row in brief["outbox"]], ["k1"])
        self.assertEqual(brief["spool"], [])
        self.assertEqual(brief["local_handoffs"], ["t1"])
        self.assertEqual(sorted(orca.reads), ["D3S-1", "D3S-3"])
        self.assertEqual(brief["handoffs"]["D3S-1"]["handoff"]["body"], "HANDOFF\nx")
        self.assertIsNone(brief["handoffs"]["D3S-3"]["handoff"])
        text = json.dumps(brief)
        self.assertNotIn("secret-token", text)
        self.assertNotIn("argv", text)

    def test_a_failed_handoff_read_marks_the_brief_incomplete(self):
        brief = self.brief(FakeOrca(fail={"D3S-3"}))
        self.assertFalse(brief["complete"])
        self.assertEqual(brief["handoffs"]["D3S-3"], {"complete": False,
                                                      "error": "Required issue context is truncated"})
        self.assertTrue(brief["handoffs"]["D3S-1"]["complete"])

    def test_spool_files_are_listed_and_an_unreadable_spool_is_incomplete(self):
        self.spool.mkdir()
        (self.spool / "send-1.json").write_text("{}")
        brief = self.brief(FakeOrca())
        self.assertEqual(brief["spool"], [str(self.spool / "send-1.json")])
        self.assertTrue(brief["complete"])
        self.spool.chmod(0o000)
        try:
            if self._can_read(self.spool):
                self.skipTest("running as a user who can read mode 000 directories")
            brief = self.brief(FakeOrca())
            self.assertFalse(brief["complete"])
            self.assertIn("spool_error", brief)
        finally:
            self.spool.chmod(0o700)

    @staticmethod
    def _can_read(path):
        try:
            list(path.iterdir())
            return True
        except OSError:
            return False

    def test_brief_includes_the_recorded_coverage_gap(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO scan_state(repo,data) VALUES(?,?)",
                       ("a/b", json.dumps({"repo": "a/b", "current": False, "ahead_by": 3})))
        brief = self.brief(FakeOrca())
        self.assertEqual(brief["scan"], [{"repo": "a/b", "current": False, "ahead_by": 3}])
        self.assertTrue(brief["complete"])

    def test_a_pending_pr_closure_is_listed_whatever_the_task_phase(self):
        with self.store.transaction() as db:
            for task_id, closed in (("t2", False), ("t3", True)):
                item = json.loads(db.execute("SELECT data FROM tasks WHERE id=?", (task_id,)).fetchone()[0])
                item["followup_completion"] = {"followup_task": "f-" + task_id, "pr_closed": closed}
                item["pull_request"] = {"url": "https://example.invalid/pull/7", "number": 7}
                db.execute("UPDATE tasks SET data=? WHERE id=?", (json.dumps(item), task_id))
        brief = self.brief(FakeOrca())
        self.assertEqual(brief["pending_closures"],
                         [{"escalated_task": "t2", "issue": "D3S-2", "followup_task": "f-t2",
                           "pr": "https://example.invalid/pull/7"}])

    def test_a_coverage_gap_error_marks_the_brief_incomplete(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO scan_state(repo,data) VALUES(?,?)",
                       ("a/b", json.dumps({"repo": "a/b", "current": False, "error": "boom"})))
        brief = self.brief(FakeOrca())
        self.assertFalse(brief["complete"])
        self.assertEqual(brief["scan"][0]["error"], "boom")

    def test_review_gap_is_a_leased_command(self):
        self.assertEqual(cli.parser().parse_args(["review-gap", "--lease", "l"]).lease, "l")
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr"):
            cli.parser().parse_args(["review-gap"])

    def test_brief_is_read_only_and_takes_no_lease(self):
        self.assertFalse(hasattr(cli.parser().parse_args(["turn-brief"]), "lease"))
        before = self.store.path.stat().st_mtime_ns
        self.brief(FakeOrca())
        with self.store.transaction(write=False) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 1)
        self.assertEqual(self.store.path.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
