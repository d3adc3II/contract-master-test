"""preflight: idle-skip before a coordinator turn (docs/plans/preflight-idle-skip.md)."""
import json
import tempfile
import unittest
from pathlib import Path

from contract_master import preflight
from contract_master.contracts import ContractError
from contract_master.store import Store
from contract_master.turns import TurnLease


def idle_brief():
    """The brief of idle turn 1582497c (2026-12-13)."""
    return {"complete": True, "tasks": [], "reviews": [],
            "scan": [{"repo": "d3hl/contract-master", "head": "e", "tip": "e", "current": True}],
            "outbox": [], "spool": [], "local_handoffs": [], "handoffs": {}}


class Steps:
    """Fake turn steps; each defaults to the idle shape and records its calls."""

    def __init__(self, **overrides):
        self.calls = []
        self.values = {
            "brief": idle_brief(),
            "reconcile": {"full_output": "/tmp/x.json", "total": 146, "queued": [], "retry": [],
                          "unqueued": {"Revision already accounted for": ["D3S-136"]}},
            "refresh": {"refreshed": False},
            "gap": {"gaps": [{"repo": "d3hl/contract-master", "current": True}]},
            "scan": {"records": []},
            "reviews": {"rows": [], "closed": {"closed": 17}},
            "outbox": [],
        }
        self.values.update(overrides)

    def _step(self, name, *args):
        self.calls.append(name)
        value = self.values[name]
        if isinstance(value, Exception):
            raise value
        return value

    def brief(self):
        return self._step("brief")

    def reconcile(self, lease):
        return self._step("reconcile", lease)

    def refresh(self, lease):
        return self._step("refresh", lease)

    def gap(self, lease):
        return self._step("gap", lease)

    def scan(self, lease):
        return self._step("scan", lease)

    def reviews(self):
        return self._step("reviews")

    def outbox(self):
        return self._step("outbox")


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.lease = TurnLease(Store(Path(self.temp.name) / "state.sqlite3"))

    def tearDown(self):
        self.temp.cleanup()

    def free(self):
        try:
            return self.lease.check()["free"]
        except ContractError:  # check() refuses while a lease is held
            return False

    def run_steps(self, hold=False, **overrides):
        steps = Steps(**overrides)
        return preflight.run(self.lease, steps, hold), steps

    def test_idle_shape_is_idle_and_ends_the_lease(self):
        result, steps = self.run_steps()
        self.assertIs(result["idle"], True)
        self.assertIsNone(result["reason"])
        self.assertIsNone(result["lease"])
        self.assertTrue(self.free())
        self.assertEqual(steps.calls, ["brief", "reconcile", "refresh", "gap", "scan", "reviews", "outbox"])

    def assert_not_idle(self, reason, **overrides):
        result, _ = self.run_steps(**overrides)
        self.assertIs(result["idle"], False)
        self.assertEqual(result["reason"], reason)
        self.assertIsNone(result["lease"])
        self.assertTrue(self.free(), reason)

    def test_not_idle_brief_incomplete(self):
        self.assert_not_idle("brief incomplete", brief={**idle_brief(), "complete": False})

    def test_not_idle_active_tasks(self):
        self.assert_not_idle("active tasks", brief={**idle_brief(), "tasks": [{"id": "task-1"}]})

    def test_not_idle_open_reviews(self):
        self.assert_not_idle("open reviews", brief={**idle_brief(), "reviews": [{"key": "a/b#1"}]})

    def test_not_idle_spool_files(self):
        self.assert_not_idle("spool files", brief={**idle_brief(), "spool": ["/tmp/s/1.json"]})

    def test_not_idle_unreadable_spool(self):
        self.assert_not_idle("brief incomplete", brief={**idle_brief(), "complete": False, "spool": None})

    def test_not_idle_local_handoffs(self):
        self.assert_not_idle("local handoffs", brief={**idle_brief(), "local_handoffs": ["task-1"]})

    def test_not_idle_queued(self):
        self.assert_not_idle("queued", reconcile={"queued": ["D3S-9 task-9"], "retry": [], "unqueued": {}})

    def test_not_idle_retry(self):
        self.assert_not_idle("retry", reconcile={"queued": [], "retry": ["D3S-9"], "unqueued": {}})

    def test_not_idle_summary_failed(self):
        self.assert_not_idle("summary failed", reconcile={"summary_failed": "disk full", "outcomes": []})

    def test_not_idle_scan_gap(self):
        self.assert_not_idle("scan gap", gap={"gaps": [{"repo": "d3hl/contract-master", "current": False}]})

    def test_not_idle_scan_records(self):
        self.assert_not_idle("scan records", scan={"records": [{"key": "a/b#2"}]})

    def test_not_idle_open_review_rows(self):
        self.assert_not_idle("open review rows", reviews={"rows": [{"key": "a/b#2"}], "closed": {}})

    def test_refresh_refusal_skips_scan(self):
        result, steps = self.run_steps(refresh=ContractError("Checkout is not on a governance base branch"),
                                       scan=AssertionError("scan must not run"))
        self.assertEqual(result["reason"], "refresh refused")
        self.assertNotIn("scan", steps.calls)
        self.assertTrue(self.free())

    def test_triage_comment_after_reconcile(self):
        row = {"sequence": 1, "key": "triage:x", "issue": "D3S-9", "status": "pending", "kind": "comment",
               "body": "TRIAGE: missing acceptance"}
        self.assert_not_idle("outbox not empty", outbox=[row])

    def test_hold_keeps_lease_only_when_not_idle(self):
        result, _ = self.run_steps(hold=True, reconcile={"queued": ["D3S-9 task-9"], "retry": []})
        self.assertFalse(result["idle"])
        self.assertTrue(result["lease"])
        self.assertFalse(self.free())
        self.lease.end(result["lease"])
        result, _ = self.run_steps(hold=True)
        self.assertTrue(result["idle"])
        self.assertIsNone(result["lease"])
        self.assertTrue(self.free())

    def test_exception_ends_lease_and_propagates(self):
        with self.assertRaises(RuntimeError):
            self.run_steps(hold=True, reconcile=RuntimeError("Linear offline"))
        self.assertTrue(self.free())

    def test_lease_refused(self):
        held = self.lease.start()
        result, steps = self.run_steps()
        self.assertEqual((result["idle"], result["reason"], result["lease"]), (False, "lease held", None))
        self.assertEqual(steps.calls, [])
        self.assertFalse(self.free())
        self.lease.end(held["lease"])

    def test_output_has_no_token(self):
        result, _ = self.run_steps(hold=True, brief={**idle_brief(), "tasks": [{"id": "task-1"}]})
        self.assertNotIn("token", json.dumps(result))
        self.assertEqual(set(result), {"idle", "reason", "lease", "brief", "reconcile", "reviews"})

    def test_idle_exit_code_is_three(self):
        self.assertEqual(preflight.IDLE_EXIT, 3)


if __name__ == "__main__":
    unittest.main()
