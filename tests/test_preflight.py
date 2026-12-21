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
    return {"complete": True, "tasks": [], "pending_closures": [], "reviews": [],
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

    def test_not_idle_pending_pr_closures(self):
        row = {"escalated_task": "task-1", "issue": "D3S-1", "followup_task": "task-2", "pr": "u"}
        self.assert_not_idle("pending PR closures", brief={**idle_brief(), "pending_closures": [row]})

    def test_active_tasks_still_win_over_pending_pr_closures(self):
        brief = {**idle_brief(), "tasks": [{"id": "task-1"}],
                 "pending_closures": [{"escalated_task": "task-2"}]}
        self.assert_not_idle("active tasks", brief=brief)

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
        self.assertEqual(set(result), {"idle", "reason", "lease", "brief", "reconcile", "gaps", "scan", "reviews"})

    def test_scan_retry_is_handed_over(self):
        """PR #161 review: the turn must see which PR read failed, since it does not rescan."""
        scan = {"records": [{"number": 7, "retry": True, "error": "Malformed pull request"}]}
        result, _ = self.run_steps(hold=True, scan=scan)
        self.assertEqual(result["reason"], "scan records")
        self.assertEqual(result["scan"], scan)
        self.lease.end(result["lease"])

    def test_gaps_are_handed_over(self):
        """PR #161 review: the turn must see which repository is behind, since it does not rerun review-gap."""
        gaps = [{"repo": "d3hl/contract-master", "head": "a", "tip": "b", "current": False}]
        result, _ = self.run_steps(hold=True, gap={"gaps": gaps})
        self.assertEqual(result["reason"], "scan gap")
        self.assertEqual(result["gaps"], gaps)
        self.lease.end(result["lease"])

    def test_owner_merge_records_are_not_work(self):
        """An `ineligible` record (owner-merge) needs no turn: coordinator-phases.md, Governance."""
        row = {"key": "d3hl/contract-master#161", "phase": "ineligible", "head_sha": "a", "url": "u",
               "reason": "Owner merges this PR"}
        result, _ = self.run_steps(brief={**idle_brief(), "reviews": [row]},
                                   scan={"records": [{**row, "number": 161}]},
                                   reviews={"rows": [row], "closed": {}})
        self.assertEqual((result["idle"], result["reason"]), (True, None))

    def test_other_open_phases_stay_work(self):
        for phase in ("verifying", "changes_requested", "awaiting_merge", "merged"):
            row = {"key": "a/b#2", "phase": phase}
            self.assert_not_idle("open reviews", brief={**idle_brief(), "reviews": [row]})
            self.assert_not_idle("scan records", scan={"records": [row]})
            self.assert_not_idle("open review rows", reviews={"rows": [row], "closed": {}})

    def test_idle_exit_code_is_three(self):
        self.assertEqual(preflight.IDLE_EXIT, 3)


class PreflightCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name) / "state.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_cli_registers_preflight(self):
        from contract_master import __main__ as cli
        self.assertFalse(hasattr(cli.parser().parse_args(["preflight"]), "lease"))
        self.assertTrue(cli.parser().parse_args(["preflight", "--hold"]).hold)
        self.assertFalse(cli.parser().parse_args(["preflight"]).hold)

    def main_exit(self, result):
        import contextlib
        import io
        from unittest import mock
        from contract_master import __main__ as cli
        out = io.StringIO()
        with mock.patch.object(cli, "run", return_value=result), \
                mock.patch("sys.argv", ["contract_master", "preflight"]), contextlib.redirect_stdout(out):
            try:
                cli.main()
            except SystemExit as exc:
                return exc.code, json.loads(out.getvalue())
        return None, json.loads(out.getvalue())

    def test_main_exits_3_only_when_idle(self):
        code, printed = self.main_exit({"idle": True, "reason": None})
        self.assertEqual(code, preflight.IDLE_EXIT)
        self.assertEqual(printed, {"ok": True, "result": {"idle": True, "reason": None}})
        code, _ = self.main_exit({"idle": False, "reason": "queued"})
        self.assertIsNone(code)

    def test_held_lease_is_released_when_the_result_cannot_be_written(self):
        """PR #161 review: a kept lease must not outlive a result the turn never sees."""
        from unittest import mock
        from contract_master import __main__ as cli

        class Broken:
            def write(self, text):
                raise OSError("No space left on device")

            def flush(self):
                pass

        lease = TurnLease(Store(self.database))
        held = lease.start()["lease"]
        argv = ["contract_master", "--database", self.database, "preflight", "--hold"]
        with mock.patch.object(cli, "run", return_value={"idle": False, "reason": "queued", "lease": held}), \
                mock.patch("sys.argv", argv), mock.patch("sys.stdout", Broken()):
            with self.assertRaises(OSError):
                cli.main()
        self.assertTrue(lease.check()["free"])

    def _fake_governance(self, registry_path=None, updated_registry=None, seen=None):
        class FakeGovernance:
            def __init__(self, store, current, lease=None, checkout=None):
                self.registry, self.lease, self.checkout = current, lease, checkout

            def refresh(self):
                if registry_path is not None and updated_registry is not None:
                    registry_path.write_text(json.dumps(updated_registry))
                    self.registry = self.checkout.read_registry()
                    return {"refreshed": True}
                return {"refreshed": False}

            def gaps(self, get):
                if seen is not None:
                    seen["gap"] = (self.lease, self.registry.get("marker"))
                return {"gaps": []}

            def scan(self, get):
                if seen is not None:
                    seen["scan"] = (self.lease, self.registry.get("marker"))
                return {"records": []}

            def list(self):
                return []

        return FakeGovernance

    def test_wiring_rereads_the_registry_after_refresh(self):
        """PR #161 review: refresh may fast-forward to a merge that changed the registry's checks."""
        from unittest import mock
        from contract_master import __main__ as cli
        from contract_master.contracts import ROOT
        registry_path = Path(self.temp.name) / "registry.json"
        registry = json.loads((ROOT / "config/registry.json").read_text())
        registry_path.write_text(json.dumps(registry))
        seen = {}
        fake = self._fake_governance(registry_path, {**registry, "marker": "after refresh"}, seen)

        class Intake:
            def __init__(self, manager, orca, workspace):
                pass

            def reconcile(self):
                return []

        args = cli.parser().parse_args(["--registry", str(registry_path), "--database", self.database, "preflight"])
        with mock.patch.object(cli, "Orca"), mock.patch.object(cli, "Intake", Intake), \
                mock.patch.object(cli.brief, "turn_brief", return_value=idle_brief()), \
                mock.patch.object(cli.governance, "Governance", fake):
            cli.run(args)
        self.assertEqual(seen["gap"][1], "after refresh")
        self.assertEqual(seen["scan"][1], "after refresh")
        self.assertTrue(seen["gap"][0])
        self.assertEqual(seen["gap"][0], seen["scan"][0])

    def test_wiring_reaches_no_write_path(self):
        from unittest import mock
        from contract_master import __main__ as cli

        class Intake:
            def __init__(self, manager, orca, workspace):
                self.lease = manager.lease

            def reconcile(self):
                return []

        def refuse(*args, **kwargs):
            raise AssertionError("write path reached")

        args = cli.parser().parse_args(["--database", self.database, "preflight", "--hold"])
        with mock.patch.object(cli, "Orca"), mock.patch.object(cli, "Intake", Intake), \
                mock.patch.object(cli.brief, "turn_brief", return_value=idle_brief()), \
                mock.patch.object(cli.governance, "Governance", self._fake_governance()), \
                mock.patch.object(cli.Outbox, "flush_all", refuse), mock.patch.object(cli.Outbox, "flush_one", refuse), \
                mock.patch.object(cli, "live_github_write", refuse), mock.patch.object(cli, "open_pr", refuse), \
                mock.patch.object(cli, "codex_merge", refuse), mock.patch.object(cli, "close_escalated_pr", refuse), \
                mock.patch.object(cli, "review_merge", refuse):
            result = cli.run(args)
        self.assertEqual((result["idle"], result["reason"], result["lease"]), (True, None, None))
        self.assertTrue(TurnLease(Store(self.database)).check()["free"])


if __name__ == "__main__":
    unittest.main()
