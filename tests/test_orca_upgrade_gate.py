"""scripts/orca_upgrade_gate.py: checks and coordinator freeze around the OrcaUP swap (D3S-192)."""
import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contract_master.contracts import ROOT

SPEC = importlib.util.spec_from_file_location("orca_upgrade_gate", ROOT / "scripts/orca_upgrade_gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

OLD, NEW = "1.4.311", "1.4.315"
SHA = "a" * 40
DISPATCH = "ctx_0123456789ab"
FAILED = subprocess.CalledProcessError(1, "command")


def worker(state="succeeded", liveness="exited", **extra):
    return {"dispatchId": "ctx_1", "state": state, "liveness": liveness, **extra}


def status(version, **runtime):
    return {"runtime": {"state": "ready", "reachable": True, "connectionState": "connected",
                        "appVersion": version, **runtime}, "graph": {"state": "ready"}}


class Host:
    """A fake RH3: answers read commands from `answers` and keeps the coordinator's enabled flag."""

    def __init__(self, **overrides):
        self.enabled, self.calls, self.on_disable, self.show_fails = True, [], None, False
        self.enable_fails, self.unreadable, self.edits_before, self.on_enable = False, False, 0, None
        self.answers = {
            "turn-check": {"free": True},
            "doctor": {"blockers": []},
            "turn-brief": {"complete": True, "tasks": [], "reviews": []},
            "orca --version": OLD + "\n",
            "orca status --json": status(OLD),
            "orca status --environment alma-worker": status(NEW),
            "automations runs": {"runs": [{"status": "completed"}, {"status": "skipped_precheck"}]},
            "worker-list --limit 100 --json": {"scope": {"source": "all"}, "workers": [worker()]},
            "worker-list --on alma-worker": {"scope": {"source": "all"}, "workers": [worker(liveness="unverifiable")]},
            "worker-show --dispatch " + DISPATCH + " --json": {
                "dispatchId": DISPATCH, "server": "alma-worker", "state": "succeeded", "asOf": "2026-12-20T02:00:00Z"},
            "worker-show --dispatch " + DISPATCH + " --environment": {
                "dispatchId": DISPATCH, "state": "succeeded", "terminalState": "released"},
            "commits?path=": [{"sha": SHA, "commit": {"committer": {"date": "2026-12-20T00:00:00Z"}}}],
            "contents/": 'worker_host_orca_version: "' + NEW + '"\n',
        }
        self.answers.update(overrides)

    def __call__(self, argv, text=False):
        joined = " ".join(argv)
        self.calls.append(joined)
        if "automations edit" in joined:
            if self.enable_fails and "--enabled" in argv:
                raise subprocess.CalledProcessError(1, argv)
            self.enabled = "--enabled" in argv
            if not self.enabled and self.on_disable:
                self.on_disable(self)
            if self.enabled and self.on_enable:
                self.on_enable(self)
            return {"automation": {"enabled": self.enabled}}
        if "automations show" in joined:
            # show_fails: only the read-back after an edit by the current command fails.
            if self.unreadable or self.show_fails and len(self.edits()) > self.edits_before:
                raise subprocess.TimeoutExpired(argv, 50)
            return {"automation": {"enabled": self.enabled}}
        for key, value in self.answers.items():
            if key in joined:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError("unexpected command: " + joined)

    def edits(self):
        return [call for call in self.calls if "automations edit" in call]


class GateCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.probe()

    def probe(self, **changes):
        record = {"dispatch_id": DISPATCH, "passed": True, "app_version": NEW, "pin_version": NEW, "pin_commit": SHA}
        (self.dir / "alma-worker-probe.json").write_text(json.dumps({**record, **changes}))

    def main(self, host, *argv, free=10 ** 12, run=None):
        out = io.StringIO()
        host.edits_before = len(host.edits())
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = gate.main([*argv, "--state-dir", str(self.dir)], run=run or host, restore=host, free=lambda: free)
        return code, json.loads(out.getvalue())

    def state(self):
        return json.loads((self.dir / "orca-upgrade.json").read_text())

    def failing_write(self, *outcomes):
        """Saving any of these outcomes fails; every other write works."""
        write = gate.write

        def fail(path, data):
            if data.get("outcome") in outcomes:
                raise OSError(28, "No space left")
            write(path, data)

        return mock.patch.object(gate, "write", side_effect=fail)


class CheckTests(GateCase):
    def test_clean_host_passes_and_changes_nothing(self):
        host = Host()
        before = sorted(path.name for path in self.dir.iterdir())
        self.assertEqual(self.main(host, "check", "--target", NEW), (0, {"ok": True, "reasons": []}))
        self.assertEqual(host.edits(), [])
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), before)

    def test_each_refusal(self):
        task = {"id": "t1", "phase": "verifying"}
        open_worker = {"scope": {"source": "all"}, "workers": [worker("running", "live")]}
        cases = {
            "turn lease": {"turn-check": FAILED},
            "doctor: registry unreadable": {"doctor": {"blockers": ["registry unreadable"]}},
            "brief incomplete": {"turn-brief": {"complete": False, "tasks": [], "reviews": []}},
            "task t1 is verifying": {"turn-brief": {"complete": True, "tasks": [task], "reviews": []}},
            "task t1 is implementing": {"turn-brief": {
                "complete": True, "tasks": [{**task, "phase": "implementing"}], "reviews": []}},
            "task t1 is awaiting_review": {"turn-brief": {
                "complete": True, "tasks": [{**task, "phase": "awaiting_review"}], "reviews": []}},
            "review x#1 is awaiting_merge": {"turn-brief": {
                "complete": True, "tasks": [], "reviews": [{"key": "x#1", "phase": "awaiting_merge"}]}},
            "coordinator run dispatched": {"automations runs": {"runs": [{"status": "dispatched"}]}},
            "coordinator run something_new": {"automations runs": {"runs": [{"status": "something_new"}]}},
            "worker ctx_1 on rh3 is running/live": {"worker-list --limit 100 --json": open_worker},
            "worker ctx_1 on alma-worker is running/live": {"worker-list --on alma-worker": open_worker},
            "worker ctx_1 on rh3 is abandoned/unverifiable": {"worker-list --limit 100 --json": {
                "scope": {"source": "all"}, "workers": [worker("abandoned", "unverifiable")]}},
            "worker ctx_1 on rh3 is running/exited": {"worker-list --limit 100 --json": {
                "scope": {"source": "all"}, "workers": [worker("running", "exited")]}},
            "workers on rh3 unreadable": {"worker-list --limit 100 --json": FAILED},
            "workers on alma-worker unreadable": {"worker-list --on alma-worker": {
                "scope": {"source": "bound"}, "workers": []}},
            "rh3 already runs " + NEW: {"orca --version": NEW + "\n"},
            "alma-worker runs " + OLD: {"orca status --environment alma-worker": status(OLD)},
            "alma-worker unreachable": {"orca status --environment alma-worker": status(NEW, reachable=False)},
            "alma-worker status unreadable": {"orca status --environment alma-worker": FAILED},
            "pve-orchenv pin unreadable": {"commits?path=": FAILED},
            "probe pin_commit": {"commits?path=": [
                {"sha": "b" * 40, "commit": {"committer": {"date": "2026-12-20T00:00:00Z"}}}]},
        }
        for reason, answers in cases.items():
            with self.subTest(reason=reason):
                code, result = self.main(Host(**answers), "check", "--target", NEW)
                self.assertEqual(code, 1)
                self.assertTrue(any(item.startswith(reason) for item in result["reasons"]), result["reasons"])

    def test_settled_workers_with_a_stale_terminal_do_not_refuse(self):
        rows = [worker("succeeded", "unverifiable", terminalState="retained"), worker("failed", "unverifiable"),
                worker("stopped"), worker("abandoned")]
        host = Host(**{"worker-list --limit 100 --json": {"scope": {"source": "all"}, "workers": rows}})
        self.assertEqual(self.main(host, "check", "--target", NEW)[0], 0)

    def test_a_later_page_of_workers_is_read(self):
        host = Host(**{
            "--cursor next": {"scope": {"source": "all"}, "workers": [worker("running", "live")]}})
        host.answers = {"--cursor next": host.answers.pop("--cursor next"), **host.answers}
        host.answers["worker-list --limit 100 --json"] = {
            "scope": {"source": "all"}, "workers": [], "nextCursor": "next"}
        self.assertEqual(self.main(host, "check", "--target", NEW)[1]["reasons"],
                         ["worker ctx_1 on rh3 is running/live"])

    def test_rh3_copy_of_an_alma_worker_record_defers_to_alma_worker(self):
        copy = worker("abandoned", None, host="alma-worker")
        mine = {"scope": {"source": "all"}, "workers": [copy]}
        proof = {"scope": {"source": "all"}, "workers": [worker("abandoned", "exited")]}
        host = Host(**{"worker-list --limit 100 --json": mine, "worker-list --on alma-worker": proof})
        self.assertEqual(self.main(host, "check", "--target", NEW)[0], 0)

    def test_rh3_copy_unknown_to_alma_worker_still_refuses(self):
        copy = {**worker("running", None, host="alma-worker"), "dispatchId": "ctx_2"}
        host = Host(**{"worker-list --limit 100 --json": {"scope": {"source": "all"}, "workers": [copy]}})
        self.assertEqual(self.main(host, "check", "--target", NEW)[1]["reasons"],
                         ["worker ctx_2 on rh3 is running/None"])

    def test_a_worker_of_rh3_itself_never_defers_to_alma_worker(self):
        rows = [worker("running", "live", host="rh3"), {**worker(host="alma-worker"), "dispatchId": "ctx_2"}]
        host = Host(**{"worker-list --limit 100 --json": {"scope": {"source": "all"}, "workers": rows}})
        self.assertEqual(self.main(host, "check", "--target", NEW)[1]["reasons"],
                         ["worker ctx_1 on rh3 is running/live"])

    def test_a_list_that_never_ends_refuses(self):
        # Without this refusal, the pages read so far would pass for the whole list.
        host = Host(**{"automations runs": {"runs": [], "nextCursor": "again"}})
        reasons = self.main(host, "check", "--target", NEW)[1]["reasons"]
        self.assertEqual(len(reasons), 1)
        self.assertIn("too many pages: automations runs", reasons[0])

    def test_an_old_unfinished_run_on_a_later_page_refuses(self):
        host = Host(**{"automations runs": {"runs": [{"status": "completed"}], "nextCursor": "older"}})
        host.answers = {"--cursor older": {"runs": [{"status": "dispatched"}], "nextCursor": None}, **host.answers}
        self.assertEqual(self.main(host, "check", "--target", NEW)[1]["reasons"], ["coordinator run dispatched"])

    def test_low_disk_refuses(self):
        code, result = self.main(Host(), "check", "--target", NEW, free=10 ** 8)
        self.assertEqual(code, 1)
        self.assertTrue(result["reasons"][0].startswith("low disk"), result)
        self.assertEqual(self.main(Host(), "check", "--target", NEW, free=gate.MIN_FREE_BYTES)[0], 0)

    def test_probe_record_must_match(self):
        for field, value in (("passed", "true"), ("passed", 1), ("app_version", OLD), ("pin_version", OLD),
                             ("pin_commit", "c" * 40)):
            with self.subTest(field=field):
                self.probe(**{field: value})
                code, result = self.main(Host(), "check", "--target", NEW)
                self.assertEqual(code, 1)
                self.assertTrue(result["reasons"][0].startswith("probe " + field), result)

    def test_missing_or_malformed_probe_record_refuses(self):
        path = self.dir / "alma-worker-probe.json"
        for text in ("{not json", "[]", None):
            with self.subTest(text=text):
                path.unlink() if text is None else path.write_text(text)
                code, result = self.main(Host(), "check", "--target", NEW)
                self.assertEqual((code, result["reasons"]), (1, ["probe record missing or unreadable"]))

    def test_target_must_be_a_version(self):
        host = Host()
        self.assertEqual(self.main(host, "check", "--target", "latest")[1]["reasons"],
                         ["target is not a version: latest"])
        self.assertEqual(host.calls, [])

    def test_a_pin_commit_time_without_a_zone_refuses(self):
        host = Host()
        host.answers["commits?path="][0]["commit"]["committer"]["date"] = "2026-12-20T00:00:00"
        reasons = self.main(host, "check", "--target", NEW)[1]["reasons"]
        self.assertEqual(len(reasons), 1)
        self.assertIn("time without a zone", reasons[0])


class FreezeTests(GateCase):
    def test_freeze_disables_the_coordinator_and_records_it(self):
        host = Host()
        self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 0)
        self.assertFalse(host.enabled)
        self.assertEqual(len(host.edits()), 1)
        self.assertIn(gate.COORDINATOR, host.edits()[0])
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("frozen", True))
        self.assertEqual(self.state()["target"], NEW)

    def test_refused_freeze_leaves_the_coordinator_enabled(self):
        host = Host(**{"turn-check": FAILED})
        self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 1)
        self.assertEqual(host.edits(), [])
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("refused", False))

    def test_frozen_is_saved_before_the_coordinator_is_disabled(self):
        # Otherwise a freeze killed in between leaves it disabled, and unfreeze would refuse to enable it.
        host, saved = Host(), []
        host.on_disable = lambda h: saved.append((self.state()["outcome"], self.state()["frozen"]))
        self.main(host, "freeze", "--target", NEW)
        self.assertEqual(saved, [("frozen", True)])

    def test_a_freeze_that_cannot_be_saved_leaves_the_coordinator_enabled(self):
        host = Host()
        with self.failing_write("frozen"):
            self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 1)
        self.assertEqual((host.enabled, host.edits()), (True, []))

    def test_a_coordinator_that_does_not_become_disabled_refuses(self):
        host = Host()
        host.on_disable = lambda h: setattr(h, "enabled", True)
        code, result = self.main(host, "freeze", "--target", NEW)
        self.assertEqual(code, 1)
        self.assertIn("coordinator automation did not become disabled", result["reasons"][0])
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("refused", False))

    def test_turn_that_starts_during_the_freeze_undoes_it(self):
        host = Host()
        host.on_disable = lambda h: h.answers.update({"turn-check": FAILED})
        code, result = self.main(host, "freeze", "--target", NEW)
        self.assertEqual(code, 1)
        self.assertTrue(result["reasons"][0].startswith("turn lease"))
        self.assertTrue(host.enabled)
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("refused", False))

    def test_whole_turn_during_the_freeze_that_left_a_merge_pending_undoes_it(self):
        pending = {"complete": True, "tasks": [{"id": "t1", "phase": "awaiting_review"}], "reviews": []}
        host = Host()
        host.on_disable = lambda h: h.answers.update({"turn-brief": pending})
        code, result = self.main(host, "freeze", "--target", NEW)
        self.assertEqual((code, result["reasons"]), (1, ["task t1 is awaiting_review"]))
        self.assertTrue(host.enabled)
        self.assertFalse(self.state()["frozen"])

    def test_spent_time_budget_after_the_freeze_still_enables_the_coordinator(self):
        host = Host()

        def run(argv, text=False):
            if host.edits():  # once spent, it stays spent: also after the coordinator is enabled again
                raise TimeoutError("budget spent")
            return host(argv, text)

        self.assertEqual(self.main(host, "freeze", "--target", NEW, run=run)[0], 1)
        self.assertTrue(host.enabled)
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("refused", False))

    def test_freeze_that_cannot_be_undone_says_so_and_stays_recorded(self):
        host = Host()
        host.show_fails = True
        code, result = self.main(host, "freeze", "--target", NEW)
        self.assertEqual(code, 1)
        self.assertTrue(any("coordinator may still be disabled" in reason for reason in result["reasons"]), result)
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("failed", True))

    def test_unsaved_outcome_keeps_the_instruction_to_enable_by_hand(self):
        host = Host()
        host.on_disable = lambda h: h.answers.update({"turn-check": FAILED})
        host.enable_fails = True
        with self.failing_write("failed"):
            code, result = self.main(host, "freeze", "--target", NEW)
        self.assertEqual(code, 1)
        for part in ("turn lease", "enable it by hand", "not saved"):
            self.assertTrue(any(part in reason for reason in result["reasons"]), (part, result))

    def test_unsaved_refusal_keeps_its_reasons(self):
        for late in (False, True):
            with self.subTest(late=late):
                host = Host(**({} if late else {"turn-check": FAILED}))
                host.on_disable = lambda h: h.answers.update({"turn-check": FAILED})
                with self.failing_write("refused"):
                    code, result = self.main(host, "freeze", "--target", NEW)
                self.assertEqual(code, 1)
                self.assertTrue(host.enabled)
                for part in ("turn lease", "not saved"):
                    self.assertTrue(any(part in reason for reason in result["reasons"]), (part, result))

    def test_unsaved_undo_never_claims_a_later_hold_by_someone_else(self):
        host = Host()
        host.on_disable = lambda h: h.answers.update({"turn-check": FAILED})
        with self.failing_write("refused"):
            self.main(host, "freeze", "--target", NEW)
        host.on_disable, host.enabled = None, False
        host.answers["turn-check"] = {"free": True}
        edits = len(host.edits())
        self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 1)
        self.assertEqual(self.main(host, "unfreeze", "--target", OLD)[0], 1)
        self.assertEqual((host.enabled, len(host.edits())), (False, edits))

    def test_coordinator_disabled_by_someone_else_refuses(self):
        host = Host()
        host.enabled = False
        code, result = self.main(host, "freeze", "--target", NEW)
        self.assertEqual((code, result["reasons"]), (1, ["coordinator is already disabled, and not by this gate"]))
        self.assertEqual(host.edits(), [])

    def test_freeze_again_for_the_same_target_passes_and_for_another_refuses(self):
        host = Host()
        self.main(host, "freeze", "--target", NEW)
        self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 0)
        self.assertEqual(len(host.edits()), 1)
        self.assertEqual(self.main(host, "freeze", "--target", "1.4.316"),
                         (1, {"ok": False, "reasons": ["coordinator is already frozen for " + NEW]}))
        self.assertEqual((self.state()["frozen"], self.state()["target"]), (True, NEW))
        self.assertFalse(host.enabled)

    def test_refused_second_freeze_keeps_the_first_one(self):
        host = Host()
        self.main(host, "freeze", "--target", NEW)
        host.answers["doctor"] = {"blockers": ["x"]}
        self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 1)
        self.assertFalse(host.enabled)
        self.assertTrue(self.state()["frozen"])

    def test_gate_never_changes_alma_worker(self):
        host = Host()
        self.main(host, "freeze", "--target", NEW)
        for call in host.calls:
            if "alma-worker" in call:
                self.assertRegex(call, r"orca (status --environment|orchestration worker-list --on) alma-worker ")


class UnfreezeTests(GateCase):
    def frozen(self, **after):
        host = Host()
        self.main(host, "freeze", "--target", NEW)
        host.answers.update({"orca --version": NEW + "\n", "orca status --json": status(NEW), **after})
        return host

    def test_healthy_upgrade_enables_the_coordinator(self):
        host = self.frozen()
        self.assertEqual(self.main(host, "unfreeze", "--target", NEW)[0], 0)
        self.assertTrue(host.enabled)
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("done", False))

    def test_each_health_failure_keeps_it_frozen(self):
        cases = {
            "rolled back": {"orca status --json": status(OLD)},
            "cli": {"orca --version": OLD + "\n"},
            "runtime": {"orca status --json": status(NEW, state="starting")},
            "graph": {"orca status --json": {**status(NEW), "graph": {"state": "blocked"}}},
            "unreadable": {"orca status --json": FAILED},
            "doctor": {"doctor": {"blockers": ["x"]}},
        }
        for name, answers in cases.items():
            with self.subTest(name=name):
                host = self.frozen(**answers)
                code, result = self.main(host, "unfreeze", "--target", NEW)
                self.assertEqual(code, 1)
                self.assertTrue(result["reasons"])
                self.assertNotIn("the coordinator is enabled", result["reasons"])
                self.assertFalse(host.enabled)
                self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("failed", True))

    def test_person_unfreezes_on_the_restored_version_after_a_rollback(self):
        host = self.frozen(**{"orca --version": OLD + "\n", "orca status --json": status(OLD)})
        self.assertEqual(self.main(host, "unfreeze", "--target", NEW)[0], 1)
        self.assertEqual(self.main(host, "unfreeze", "--target", OLD)[0], 0)
        self.assertTrue(host.enabled)

    def test_unconfirmed_enable_is_recorded_and_a_second_unfreeze_settles_it(self):
        host = self.frozen()
        host.show_fails = True
        code, result = self.main(host, "unfreeze", "--target", NEW)
        self.assertEqual(code, 1)
        self.assertIn("run unfreeze again", result["reasons"][0])
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("failed", True))
        host.show_fails = False
        self.assertEqual(self.main(host, "unfreeze", "--target", NEW)[0], 0)
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("done", False))

    def test_unsaved_result_after_enabling_says_the_coordinator_is_enabled(self):
        host = self.frozen()
        with self.failing_write("done"):
            code, result = self.main(host, "unfreeze", "--target", NEW)
        self.assertEqual(code, 1)
        self.assertIn("coordinator is enabled", result["reasons"][0])
        self.assertTrue(host.enabled)
        edits = len(host.edits())
        self.assertEqual(self.main(host, "unfreeze", "--target", NEW)[0], 0)
        self.assertEqual((self.state()["outcome"], self.state()["frozen"]), ("done", False))
        self.assertEqual(len(host.edits()), edits)

    def test_state_that_cannot_be_saved_leaves_the_coordinator_disabled(self):
        host = self.frozen()
        with self.failing_write("failed", "done"):
            self.assertEqual(self.main(host, "unfreeze", "--target", NEW)[0], 1)
        self.assertFalse(host.enabled)

    def test_retry_never_undoes_a_later_hold_by_someone_else(self):
        host = self.frozen()
        with self.failing_write("done"):
            self.main(host, "unfreeze", "--target", NEW)
        host.enabled = False
        edits = len(host.edits())
        for _ in range(2):
            code, result = self.main(host, "unfreeze", "--target", NEW)
            self.assertEqual(code, 1)
            self.assertIn("someone else may have disabled it", result["reasons"][0])
        self.assertEqual((host.enabled, len(host.edits())), (False, edits))

    def test_a_hold_placed_after_a_person_enabled_it_is_kept(self):
        host = self.frozen(doctor={"blockers": ["x"]})
        host.enabled = True  # by a person, while the gate still counts it as frozen
        self.assertIn("the coordinator is enabled", self.main(host, "unfreeze", "--target", NEW)[1]["reasons"])
        host.enabled, host.answers["doctor"], edits = False, {"blockers": []}, len(host.edits())
        code, result = self.main(host, "unfreeze", "--target", NEW)
        self.assertEqual(code, 1)
        self.assertIn("someone else may have disabled it", result["reasons"][0])
        self.assertEqual((host.enabled, len(host.edits())), (False, edits))

    def test_an_unconfirmed_enable_says_why(self):
        def ignored(host):
            host.enabled = False

        for setting, value, why in (("enable_fails", True, "CalledProcessError"),
                                    ("show_fails", True, "TimeoutExpired"),
                                    ("on_enable", ignored, "did not become enabled")):
            with self.subTest(setting=setting):
                host = self.frozen()
                setattr(host, setting, value)
                self.assertIn(why, self.main(host, "unfreeze", "--target", NEW)[1]["reasons"][0])
                (self.dir / "orca-upgrade.json").unlink()

    def test_failed_health_on_a_retry_still_says_the_coordinator_is_enabled(self):
        for readable in (True, False):
            with self.subTest(readable=readable):
                host = self.frozen()
                host.show_fails = True
                self.main(host, "unfreeze", "--target", NEW)
                host.show_fails, host.unreadable = False, not readable
                host.answers["doctor"] = {"blockers": ["x"]}
                code, result = self.main(host, "unfreeze", "--target", NEW)
                self.assertEqual(code, 1)
                self.assertIn("doctor: x", result["reasons"])
                wanted = "the coordinator is enabled" if readable else "it may be enabled"
                self.assertTrue(any(wanted in reason for reason in result["reasons"]), result)

    def test_hold_placed_before_the_read_back_is_kept(self):
        def held(host):
            host.enabled = False

        def held_after_a_timeout(host):
            host.enabled = False
            raise subprocess.TimeoutExpired("orca", 50)

        for during in ("freeze", "unfreeze"):
            for hold in (held, held_after_a_timeout):
                with self.subTest(during=during, hold=hold.__name__):
                    if during == "freeze":
                        host = Host()
                        host.on_disable = lambda h: h.answers.update({"turn-check": FAILED})
                    else:
                        host = self.frozen()
                    host.on_enable = hold
                    self.assertEqual(self.main(host, during, "--target", NEW)[0], 1)
                    host.on_enable, edits = None, len(host.edits())
                    code, result = self.main(host, "unfreeze", "--target", NEW if during == "unfreeze" else OLD)
                    self.assertEqual(code, 1)
                    self.assertIn("someone else may have disabled it", result["reasons"][0])
                    self.assertEqual((host.enabled, len(host.edits())), (False, edits))
                    (self.dir / "orca-upgrade.json").unlink()

    def test_enable_that_never_took_effect_can_be_repeated(self):
        host = self.frozen()
        host.enable_fails = True
        code, result = self.main(host, "unfreeze", "--target", NEW)
        self.assertEqual(code, 1)
        self.assertIn("run unfreeze again", result["reasons"][0])
        host.enable_fails = False
        self.assertEqual(self.main(host, "unfreeze", "--target", NEW)[0], 0)
        self.assertTrue(host.enabled)

    def test_unfreeze_never_enables_what_the_gate_did_not_freeze(self):
        host = Host()
        host.enabled = False
        self.assertEqual(self.main(host, "unfreeze", "--target", OLD)[0], 1)
        self.assertEqual(host.edits(), [])


class GatedVersionTests(GateCase):
    """The state keeps `gated`, the last version upgraded through the gate, so Sweepie can report one that was not."""

    def frozen(self, before):
        """RH3 on `before`, whatever installed it, frozen for the swap to NEW; the last gated version is OLD."""
        (self.dir / "orca-upgrade.json").write_text(json.dumps({"target": OLD, "outcome": "done", "frozen": False}))
        host = Host(**{"orca --version": before + "\n"})
        self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 0)
        return host

    def unfreeze(self, host, running, target):
        host.answers.update({"orca --version": running + "\n", "orca status --json": status(running)})
        return self.main(host, "unfreeze", "--target", target)[0]

    def test_only_a_finished_upgrade_becomes_the_gated_version(self):
        host = self.frozen(OLD)
        self.assertEqual(self.state()["gated"], OLD)
        self.assertEqual(self.unfreeze(host, NEW, NEW), 0)
        self.assertEqual(self.state()["gated"], NEW)

    def test_a_refusal_keeps_the_gated_version(self):
        (self.dir / "orca-upgrade.json").write_text(json.dumps({"target": OLD, "outcome": "done", "frozen": False}))
        self.assertEqual(self.main(Host(doctor=FAILED), "freeze", "--target", NEW)[0], 1)
        self.assertEqual((self.state()["outcome"], self.state()["gated"]), ("refused", OLD))

    def test_a_rollback_to_a_version_that_skipped_the_gate_does_not_make_it_gated(self):
        host = self.frozen("1.4.313")
        self.assertEqual(self.unfreeze(host, "1.4.313", "1.4.313"), 0)
        self.assertEqual((self.state()["outcome"], self.state()["gated"]), ("done", OLD))

    def test_a_rollback_after_the_first_freeze_ever_names_no_gated_version(self):
        host = Host()
        self.main(host, "freeze", "--target", NEW)
        self.assertEqual(self.unfreeze(host, OLD, OLD), 0)
        self.assertEqual(self.main(host, "freeze", "--target", NEW)[0], 0)
        self.assertIsNone(self.state()["gated"])

    def test_a_mistyped_unfreeze_does_not_forget_what_the_swap_was_for(self):
        host = self.frozen(OLD)
        self.assertEqual(self.unfreeze(host, NEW, "1.4.351"), 1)
        self.assertEqual((self.state()["frozen_for"], self.state()["gated"]), (NEW, OLD))
        self.assertEqual(self.unfreeze(host, NEW, NEW), 0)
        self.assertEqual(self.state()["gated"], NEW)


class RecordProbeTests(GateCase):
    def setUp(self):
        super().setUp()
        (self.dir / "alma-worker-probe.json").unlink()
        self.isolation()

    def isolation(self, **changes):
        folder = self.dir / "probe-isolation"
        folder.mkdir(exist_ok=True)
        result = {"dispatch_id": DISPATCH, "environment": "alma-worker", "checked_at": "2026-12-20T01:59:00Z",
                  "app_version": NEW,
                  "endpoint_reachable_from_rh3": True, "coordinator_credentials_blocked": True}
        (folder / (DISPATCH + ".json")).write_text(json.dumps({**result, **changes}))

    def record(self, host=None, dispatch=DISPATCH):
        return self.main(host or Host(), "record-probe", dispatch)

    def test_passing_probe_is_recorded_from_read_only_sources(self):
        host = Host()
        before = (self.dir / "probe-isolation" / (DISPATCH + ".json")).read_text()
        self.assertEqual(self.record(host)[0], 0)
        record = json.loads((self.dir / "alma-worker-probe.json").read_text())
        self.assertEqual({key: record[key] for key in ("dispatch_id", "passed", "app_version", "pin_version",
                                                        "pin_commit", "finished_at")},
                         {"dispatch_id": DISPATCH, "passed": True, "app_version": NEW, "pin_version": NEW,
                          "pin_commit": SHA, "finished_at": "2026-12-20T02:00:00Z"})
        self.assertEqual((self.dir / "probe-isolation" / (DISPATCH + ".json")).read_text(), before)
        self.assertEqual(host.edits(), [])
        self.assertEqual(self.main(Host(), "check", "--target", NEW)[0], 0)

    def refused(self, host=None, dispatch=DISPATCH):
        self.assertEqual(self.record(host, dispatch)[0], 1)
        self.assertFalse((self.dir / "alma-worker-probe.json").exists())

    def test_bad_isolation_results_are_refused(self):
        for changes in ({"dispatch_id": "ctx_ffffffffffff"}, {"environment": "rh3"},
                        {"coordinator_credentials_blocked": False}, {"coordinator_credentials_blocked": "true"},
                        {"endpoint_reachable_from_rh3": False}, {"endpoint_reachable_from_rh3": 1},
                        {"app_version": OLD}, {"app_version": None}, {"checked_at": "yesterday"},
                        {"checked_at": "2026-12-20T01:59:00"},
                        {"checked_at": "2026-12-19T23:59:00Z"}):
            with self.subTest(changes=changes):
                self.isolation(**changes)
                self.refused()

    def test_times_that_both_lack_a_zone_are_refused(self):
        host = Host()
        host.answers["commits?path="][0]["commit"]["committer"]["date"] = "2026-12-20T00:00:00"
        self.isolation(checked_at="2026-12-20T01:59:00")
        self.refused(host)

    def test_missing_or_malformed_isolation_result_is_refused(self):
        path = self.dir / "probe-isolation" / (DISPATCH + ".json")
        for text in ("{", "[]", None):
            with self.subTest(text=text):
                path.unlink() if text is None else path.write_text(text)
                self.refused()

    def test_unsettled_wrong_host_or_unreleased_dispatch_is_refused(self):
        show = "worker-show --dispatch " + DISPATCH
        for key, change in ((" --json", {"dispatchId": "ctx_1"}), (" --environment", {"dispatchId": "ctx_1"}),
                            (" --json", {"state": "running"}), (" --json", {"server": "other"}),
                            (" --environment", {"terminalState": "retained"}), (" --environment", {"state": "failed"})):
            with self.subTest(change=change):
                host = Host()
                host.answers[show + key] = {**host.answers[show + key], **change}
                self.refused(host)

    def test_version_other_than_the_pin_is_refused(self):
        self.refused(Host(**{"orca status --environment alma-worker": status(OLD)}))

    def test_dispatch_id_cannot_leave_the_result_directory(self):
        host = Host()
        self.refused(host, "../../etc/passwd")
        self.assertEqual(host.calls, [])
        self.assertEqual(self.record(host, "ctx_1/../ctx_1")[1]["reasons"], ["not a Dispatch id: ctx_1/../ctx_1"])


class DefaultRunnerTests(GateCase):
    def test_the_checks_share_one_budget_and_putting_the_coordinator_back_has_its_own(self):
        host, now, deadlines = Host(), [1000.0], []
        host.on_disable = lambda h: h.answers.update({"turn-check": FAILED})

        def run_command(argv, deadline, text=False):
            deadlines.append((" ".join(argv[1:]), deadline - now[0], deadline))
            now[0] += 5
            return host(argv, text)

        with mock.patch.object(gate.precheck, "run_command", side_effect=run_command), \
                mock.patch.object(gate.time, "monotonic", side_effect=lambda: now[0]), \
                mock.patch.object(gate.shutil, "disk_usage", return_value=mock.Mock(free=10 ** 12)) as disk, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gate.main(["freeze", "--target", NEW, "--state-dir", str(self.dir)]), 1)
        disk.assert_called_with("/opt/orca")
        self.assertTrue(host.enabled)
        enable = next(n for n, (command, _, _) in enumerate(deadlines) if "--enabled" in command)
        self.assertEqual({deadline for _, _, deadline in deadlines[:enable]}, {1000.0 + gate.BUDGET_SECONDS})
        self.assertEqual([left for _, left, _ in deadlines[enable:]], [gate.RESTORE_SECONDS] * 2)


class WriteTests(unittest.TestCase):
    def test_each_write_uses_its_own_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.with_suffix(".tmp").mkdir()  # a fixed temporary name would collide with this
            gate.write(path, {"n": 1})
            self.assertEqual(json.loads(path.read_text()), {"n": 1})
            self.assertEqual(sorted(item.name for item in Path(directory).iterdir()), ["result.json", "result.tmp"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_failed_write_is_an_error_and_keeps_the_old_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            gate.write(path, {"n": 1})
            with mock.patch.object(gate.os, "replace", side_effect=OSError(28, "No space left")):
                with self.assertRaises(OSError):
                    gate.write(path, {"n": 2})
            self.assertEqual(json.loads(path.read_text()), {"n": 1})
            self.assertEqual([item.name for item in Path(directory).iterdir()], ["result.json"])


if __name__ == "__main__":
    unittest.main()
