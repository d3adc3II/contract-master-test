"""Direct seam tests for the follow-up issue module (D3S-292)."""
import importlib.util
import subprocess
import sys
import unittest

from contract_master.contracts import ContractError, ROOT
from contract_master.store import Store

import test_followup_close as close_tests


class FollowupImportTests(unittest.TestCase):
    def test_followup_imports_without_manager_and_followup_draft_is_removed(self):
        self.assertIsNone(importlib.util.find_spec("contract_master.followup_draft"))
        probe = ("import sys, contract_master.followup; "
                 "assert 'contract_master.manager' not in sys.modules")
        result = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class FollowupSeamTests(close_tests.FollowupCloseFixture):
    def test_closure_pending_and_pending_closures_agree_across_states(self):
        from contract_master import followup

        self.close_ready()
        with self.manager.store.transaction(write=False) as db:
            task = Store.task(db, self.followup_id)
            self.assertTrue(followup.closure_pending(db, task))
            pending = followup.pending_closures(db)
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["followup_task"], self.followup_id)
            self.assertNotIn("left_to_person", pending[0])

        # Hand off to a person: still pending for both claim recovery and brief while owned.
        app = close_tests.CloseApp(self.head)
        result = self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertFalse(result["closed"])
        with self.manager.store.transaction(write=False) as db:
            task = Store.task(db, self.followup_id)
            self.assertTrue(followup.closure_pending(db, task))
            pending = followup.pending_closures(db)
            self.assertEqual(len(pending), 1)
            self.assertIn("left_to_person", pending[0])

        # Once released, brief no longer lists the handed-off closure.
        self.manager.release(self.followup_id, self.followup_token, "orca:settled")
        with self.manager.store.transaction(write=False) as db:
            self.assertEqual(followup.pending_closures(db), [])

    def test_closed_pr_is_not_pending_in_either_query(self):
        from contract_master import followup

        self.close_ready()
        app = close_tests.CloseApp(self.esc)
        result = self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertTrue(result["closed"])
        with self.manager.store.transaction(write=False) as db:
            task = Store.task(db, self.followup_id)
            self.assertFalse(followup.closure_pending(db, task))
            self.assertEqual(followup.pending_closures(db), [])

    def test_read_ancestry_and_escalated_repo_hide_followup_of(self):
        from contract_master import followup

        self.start_followup()
        self.run_followup(self.head, self.merged)
        self.assertIsNone(followup.read_ancestry(self.manager.task, self.followup_id, None))
        self.assertIsNone(followup.read_ancestry(self.manager.task, self.task_id, str(self.work)))
        ancestry = followup.read_ancestry(self.manager.task, self.followup_id, str(self.work))
        self.assertEqual(ancestry, {"ancestor": self.esc, "commit": self.head, "descends": True})

        task, repo_id = followup.escalated_repo(self.manager.task, self.followup_id)
        self.assertEqual(task["id"], self.followup_id)
        self.assertEqual(repo_id, "example/repo")
        with self.assertRaises(ContractError):
            followup.escalated_repo(self.manager.task, self.task_id)


if __name__ == "__main__":
    unittest.main()
