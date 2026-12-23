"""scripts/bot_precheck.py: wake Sweepie and PR desk only when findings change (docs/plans/bot-precheck.md)."""
import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from contract_master.contracts import ROOT

SPEC = importlib.util.spec_from_file_location("bot_precheck", ROOT / "scripts/bot_precheck.py")
precheck = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(precheck)

SGT = ZoneInfo("Asia/Singapore")
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=SGT).timestamp()
HOUR = 3600


def fake(responses):
    """A `run` that answers by the first key contained in the joined argv."""
    def run(argv, text=False):
        joined = " ".join(argv)
        for key, value in responses.items():
            if key in joined:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError("unexpected command: " + joined)
    return run


def skills(*ops_by_skill, not_installed=()):
    """`orca skills update --all --dry-run --json` output: (name, kind) pairs, one op each."""
    return {"executed": False, "notInstalled": list(not_installed), "plan": {"skills": [
        {"name": name, "ops": [{"path": "/x/" + name, "kind": kind}]} for name, kind in ops_by_skill]}}


def alma(version="1.4.302", reachable=True):
    """`orca status --environment alma-worker --json` result."""
    return {"runtime": {"reachable": reachable, "appVersion": version}}


def pin(version):
    return "worker_host_opencode_version: \"2.1.4\"\nworker_host_orca_version: \"" + version + "\"\n"


ALMA = "orca status --environment alma-worker --json"
PIN = "show origin/main:ansible/roles/worker_host/vars/main.yml"
QUIET_HOSTS = {
    "orca --version": "1.4.302\n",
    ALMA: alma(),
    PIN: pin("1.4.302"),
    "orca skills update --all --dry-run --json": skills(("orca-cli", "keep")),
}


def hosts(**overrides):
    """Quiet coordinator host with some answers replaced."""
    return fake({**QUIET_HOSTS, **overrides})


def ops(blockers=(), tasks=(), reviews=(), spool=(), complete=True, enabled=True, last_run=NOW - HOUR,
        status="completed", host_overrides=None):
    return fake({**QUIET_HOSTS, **(host_overrides or {}),
        "contract_master doctor": {"blockers": list(blockers)},
        "contract_master turn-brief": {"complete": complete, "tasks": list(tasks), "reviews": list(reviews),
                                       "outbox": [], "spool": list(spool)},
        "automations show": {"automation": {"enabled": enabled}},
        "automations runs": {"runs": [{"status": status, "scheduledFor": last_run * 1000}]},
    })


QUIET_PRS = fake({"--state open": [], "--state merged": []})


class FindingTests(unittest.TestCase):
    def test_ops_findings_from_doctor_brief_and_coordinator(self):
        run = ops(blockers=["registry unreadable"],
                  tasks=[{"id": "task-1", "phase": "verifying", "attempt": 2, "blocked": "escalated",
                          "needs_replan": False}],
                  enabled=False, last_run=NOW - 27 * HOUR)
        self.assertEqual(precheck.ops_findings(run, NOW), {
            "doctor:registry unreadable", "task:task-1:verifying:a2:blocked",
            "coordinator:disabled", "coordinator:stale"})

    def test_ops_quiet_state_has_no_findings(self):
        self.assertEqual(precheck.ops_findings(ops(), NOW), set())

    def test_ops_reviews_spool_replan_and_failed_run(self):
        run = ops(tasks=[{"id": "task-2", "phase": "planning", "attempt": 1, "blocked": None,
                          "needs_replan": True}],
                  reviews=[{"key": "d3hl/x#5", "phase": "verifying", "head_sha": "abcdef1234567890"}],
                  spool=["/tmp/a.json", "/tmp/b.json"], status="dispatch_failed")
        self.assertEqual(precheck.ops_findings(run, NOW), {
            "task:task-2:planning:a1:replan", "review:d3hl/x#5:verifying:abcdef123456", "spool:2",
            "coordinator:dispatch_failed"})

    def test_run_without_scheduled_for_uses_created_at(self):
        run = fake({
            "contract_master doctor": {"blockers": []},
            "contract_master turn-brief": {"complete": True, "tasks": [], "reviews": [], "spool": []},
            "automations show": {"automation": {"enabled": True}},
            "automations runs": {"runs": [{"status": "completed", "scheduledFor": None,
                                           "createdAt": (NOW - HOUR) * 1000}]},
        })
        self.assertEqual(precheck.ops_findings(run, NOW), set())

    def test_command_past_the_deadline_is_not_started(self):
        with self.assertRaises(TimeoutError):
            precheck.run_command(["false"], deadline=0)

    def test_command_cut_short_by_the_deadline_is_a_spent_budget(self):
        with self.assertRaises(TimeoutError):
            precheck.run_command(["sleep", "5"], deadline=time.monotonic() + 1.2)

    def test_incomplete_brief_is_a_finding(self):
        self.assertEqual(precheck.ops_findings(ops(complete=False), NOW), {"brief:incomplete"})

    def test_prs_pending_failed_changes_requested_and_merged(self):
        sha = "0123456789abcdef"
        run = fake({"--state open": [
            {"number": 7, "headRefOid": sha, "latestReviews": [], "statusCheckRollup": [
                {"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""},
                {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}]},
            {"number": 8, "headRefOid": sha, "latestReviews": [], "statusCheckRollup": [
                {"__typename": "StatusContext", "state": "FAILURE"},
                {"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""}]},
            {"number": 9, "headRefOid": sha, "statusCheckRollup": [
                {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SKIPPED"}],
             "latestReviews": [{"author": {"login": "someone"}, "state": "CHANGES_REQUESTED"},
                               {"author": {"login": "coderabbitai"}, "state": "CHANGES_REQUESTED"}]},
        ], "--state merged": [{"number": 6}]})
        self.assertEqual(precheck.prs_findings(run, ["d3hl/x"]), {
            "pr:d3hl/x#7:0123456789ab:pending", "pr:d3hl/x#8:0123456789ab:failed",
            "pr:d3hl/x#9:changes-requested", "merged:d3hl/x#6"})

    def test_repos_come_from_the_registry(self):
        repos = precheck.repos(ROOT / "config/registry.json")
        self.assertIn("d3hl/contract-master", repos)
        self.assertEqual(repos, sorted(repos))


class HostFindingTests(unittest.TestCase):
    def test_retired_rh1_is_never_contacted(self):
        calls = []

        def run(argv, text=False):
            calls.append(argv)
            if argv[0] == "ssh":
                raise AssertionError("retired RH1 must not be contacted")
            return hosts()(argv, text=text)

        self.assertEqual(precheck.host_findings(run), set())
        self.assertTrue(calls)
        self.assertFalse(any("ssh" in argv for argv in calls))

    def test_kept_skills_have_no_findings(self):
        self.assertEqual(precheck.host_findings(hosts()), set())

    def test_skill_changes_and_missing_skills_on_rh3(self):
        run = hosts(**{
            "orca skills update --all --dry-run --json": skills(("orca-cli", "keep"), ("orca-linear", "replace"),
                                                                ("orca-linear", "replace")),
        })
        self.assertEqual(precheck.host_findings(run),
                         {"skills:rh3:orca-linear:replace"})

    def test_missing_rh3_skills_are_reported(self):
        run = hosts(**{"orca skills update --all --dry-run --json": skills(not_installed=["orca-cli"])})
        self.assertEqual(precheck.host_findings(run), {"skills:rh3:orca-cli:not-installed"})

    def test_local_failure_still_raises(self):
        with self.assertRaises(RuntimeError):
            precheck.host_findings(hosts(**{"orca --version": RuntimeError("orca missing")}))

    def test_alma_worker_version_skew_against_rh3(self):
        run = hosts(**{ALMA: alma("1.4.299"), PIN: pin("1.4.299")})
        self.assertEqual(precheck.host_findings(run), {"orca:skew:rh3=1.4.302,alma-worker=1.4.299"})

    def test_alma_worker_version_differs_from_the_pve_orchenv_pin(self):
        run = hosts(**{PIN: pin("1.4.281")})
        self.assertEqual(precheck.host_findings(run), {"orca:pin:alma-worker=1.4.302,pve-orchenv=1.4.281"})

    def test_unreachable_alma_worker_is_a_finding_not_an_error(self):
        for answer in (alma(None, reachable=False), RuntimeError("not ok"),
                       subprocess.CalledProcessError(1, "orca"), subprocess.TimeoutExpired("orca", 50)):
            with self.subTest(answer=answer):
                self.assertEqual(precheck.host_findings(hosts(**{ALMA: answer})), {"orca:alma-worker:unreachable"})

    def test_reachable_alma_worker_without_a_version_still_raises(self):
        with self.assertRaises(ValueError):
            precheck.host_findings(hosts(**{ALMA: alma(None)}))

    def test_spent_time_budget_is_not_reported_as_unreachable(self):
        with self.assertRaises(TimeoutError):
            precheck.host_findings(hosts(**{ALMA: TimeoutError("budget spent")}))

    def test_unreadable_pve_orchenv_checkout_skips_only_the_pin_check(self):
        run = hosts(**{ALMA: alma("1.4.299"), PIN: subprocess.CalledProcessError(128, "git")})
        self.assertEqual(precheck.host_findings(run), {"orca:skew:rh3=1.4.302,alma-worker=1.4.299"})

    def test_pin_file_without_the_pin_still_raises(self):
        with self.assertRaises(ValueError):
            precheck.host_findings(hosts(**{PIN: "worker_host_opencode_version: \"2.1.4\"\n"}))

    def test_alma_worker_is_only_ever_asked_for_its_status(self):
        calls = []

        def run(argv, text=False):
            calls.append(argv)
            return hosts()(argv, text=text)

        precheck.host_findings(run)
        self.assertEqual([argv[1:] for argv in calls if "alma-worker" in argv],
                         [["status", "--environment", "alma-worker", "--json"]])

    def test_run_command_text_mode_returns_stdout(self):
        self.assertEqual(precheck.run_command(["echo", "1.4.302"], deadline=10 ** 12, text=True), "1.4.302\n")


class DecideTests(unittest.TestCase):
    def test_decide_wakes_on_new_and_resolved_but_not_on_aged_out_merged(self):
        state = {"findings": ["merged:r#1", "pr:r#2:abc:pending"], "daily": "2026-12-09"}
        self.assertFalse(precheck.decide("prs", {"merged:r#1", "pr:r#2:abc:pending"}, state, NOW)[0])
        self.assertTrue(precheck.decide("prs", {"merged:r#1", "pr:r#2:abc:pending", "merged:r#3"}, state, NOW)[0])
        self.assertTrue(precheck.decide("prs", {"merged:r#1"}, state, NOW)[0])
        wake, new = precheck.decide("prs", {"pr:r#2:abc:pending"}, state, NOW)
        self.assertFalse(wake)
        self.assertEqual(new["findings"], ["pr:r#2:abc:pending"])

    def test_daily_due_once_after_0800_singapore(self):
        before = datetime(2026, 12, 9, 7, 59, tzinfo=SGT).timestamp()
        at = datetime(2026, 12, 9, 8, 0, tzinfo=SGT).timestamp()
        state = {"findings": [], "daily": "2026-12-08"}
        self.assertFalse(precheck.decide("ops", set(), state, before)[0])
        wake, new = precheck.decide("ops", set(), state, at)
        self.assertTrue(wake)
        self.assertEqual(new["daily"], "2026-12-09")
        self.assertFalse(precheck.decide("ops", set(), new, at + HOUR)[0])
        self.assertFalse(precheck.decide("prs", set(), state, at)[0])


class MainTests(unittest.TestCase):
    def main(self, directory, mode="prs", run=QUIET_PRS):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            code = precheck.main([mode, "--state-dir", directory], run=run, now=NOW)
        return code, err.getvalue()

    def test_main_first_run_wakes_and_writes_state(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.main(directory)[0], 0)
            state = json.loads((Path(directory) / "bot-precheck-prs.json").read_text())
            self.assertEqual(state["findings"], [])

    def test_main_unchanged_skips(self):
        with tempfile.TemporaryDirectory() as directory:
            self.main(directory)
            self.assertEqual(self.main(directory)[0], 1)

    def test_main_ops_wakes_on_pending_rh3_skill_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            self.main(directory, "ops", ops())
            pending = ops(host_overrides={"orca skills update --all --dry-run --json":
                                         skills(("orca-cli", "replace"))})
            self.assertEqual(self.main(directory, "ops", pending)[0], 0)

    def test_retired_rh1_findings_clear_once_then_skip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bot-precheck-ops.json"
            path.write_text(json.dumps({"findings": ["host:rh1:unreachable", "skills:rh1:orca-cli:replace",
                                                     "orca:skew:rh3=1.4.302,rh1-cli=1.4.299,rh1-app=1.4.274"],
                                        "daily": "2026-12-09"}))
            self.assertEqual(self.main(directory, "ops", ops())[0], 0)
            self.assertEqual(json.loads(path.read_text())["findings"], ["sweep:never-ran"])
            self.assertEqual(self.main(directory, "ops", ops())[0], 1)

    def test_main_ops_after_daily_and_quiet_skips(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.main(directory, "ops", ops())[0], 0)
            self.assertEqual(self.main(directory, "ops", ops())[0], 1)

    def upgrade_findings(self, gate_state, rh3="1.4.302"):
        """The `upgrade:` findings of an `ops` run after the gate saved `gate_state`, with RH3 on `rh3`."""
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "orca-upgrade.json").write_text(json.dumps(gate_state))
            run = ops(host_overrides={"orca --version": rh3 + "\n", ALMA: alma(rh3), PIN: pin(rh3)})
            self.assertEqual(self.main(directory, "ops", run), (0, ""))
            state = json.loads((Path(directory) / "bot-precheck-ops.json").read_text())
            return [finding for finding in state["findings"] if finding.startswith("upgrade:")]

    def test_main_ops_reports_an_upgrade_gate_outcome_until_it_is_done(self):
        with tempfile.TemporaryDirectory() as directory:
            self.main(directory, "ops", ops())
            gate = Path(directory) / "orca-upgrade.json"
            for outcome, expected in (("failed", ["upgrade:1.4.302:failed"]), ("done", [])):
                gate.write_text(json.dumps({"target": "1.4.302", "outcome": outcome}))
                self.assertEqual(self.main(directory, "ops", ops())[0], 0)
                state = json.loads((Path(directory) / "bot-precheck-ops.json").read_text())
                self.assertEqual(state["findings"], ["sweep:never-ran"] + expected)

    def test_main_ops_reports_an_rh3_version_that_skipped_the_gate(self):
        # 2026-12-22: the gate's last upgrade was 1.4.314, and a swap script without the gate installed 1.4.319.
        self.assertEqual(self.upgrade_findings({"target": "1.4.314", "outcome": "done", "frozen": False}, "1.4.319"),
                         ["upgrade:ungated:rh3=1.4.319"])

    def test_main_ops_reports_a_swap_that_ignored_a_refusal(self):
        refused = {"target": "1.4.319", "outcome": "refused", "frozen": False, "gated": "1.4.314"}
        self.assertEqual(self.upgrade_findings(refused, "1.4.319"),
                         ["upgrade:1.4.319:refused", "upgrade:ungated:rh3=1.4.319"])
        self.assertEqual(self.upgrade_findings(refused, "1.4.314"), ["upgrade:1.4.319:refused"])

    def test_main_ops_does_not_call_a_gated_swap_in_progress_ungated(self):
        frozen = {"target": "1.4.319", "outcome": "frozen", "frozen": True, "frozen_for": "1.4.319", "gated": "1.4.314"}
        for rh3 in ("1.4.314", "1.4.319"):
            with self.subTest(rh3=rh3):
                self.assertEqual(self.upgrade_findings(frozen, rh3), ["upgrade:1.4.319:frozen"])
        self.assertEqual(self.upgrade_findings(frozen, "1.4.320"),
                         ["upgrade:1.4.319:frozen", "upgrade:ungated:rh3=1.4.320"])
        mistyped = {**frozen, "target": "1.4.391", "outcome": "failed"}  # `unfreeze` with a wrong version
        self.assertEqual(self.upgrade_findings(mistyped, "1.4.319"), ["upgrade:1.4.391:failed"])

    def test_main_ops_reports_the_checkout_sweep(self):
        fine = {"ran_at": NOW - HOUR, "error": None, "not_hidden": [], "removable": [], "removed": [], "kept": {},
                "idle": []}
        cases = [
            (None, ["sweep:never-ran"]),
            ({**fine, "error": "RuntimeError()"}, ["sweep:failed"]),
            ({**fine, "ran_at": NOW - 13 * 24 * HOUR}, ["sweep:missed"]),
            ({**fine, "not_hidden": ["/x"]}, ["sweep:not-hidden:1"]),
            (fine, []),
        ]
        for result, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                if result:
                    (Path(directory) / "sweep-result.json").write_text(json.dumps(result))
                self.main(directory, "ops", ops())
                state = json.loads((Path(directory) / "bot-precheck-ops.json").read_text())
                self.assertEqual([item for item in state["findings"] if not item.startswith("sweep:list:")], expected)

    def test_main_ops_wakes_when_the_sweep_lists_change_and_not_when_only_the_time_does(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sweep-result.json"
            result = {"ran_at": NOW - HOUR, "error": None, "not_hidden": [], "removable": [], "removed": [],
                      "kept": {"/a": "in use"}, "idle": []}
            codes = []
            for change in ({}, {"ran_at": NOW}, {"kept": {"/a": "in use", "/b": "in use"}},
                           {"kept": {"/a": "in use", "/b": "in use"},
                            "workspaces": {"removable": {"/w": "finished (PR #1 merged)"}, "removed": [], "kept": {}}}):
                path.write_text(json.dumps({**result, **change}))
                codes.append(self.main(directory, "ops", ops())[0])
            self.assertEqual(codes, [0, 1, 0, 0])

    def test_main_error_wakes_and_keeps_state(self):
        with tempfile.TemporaryDirectory() as directory:
            self.main(directory)
            path = Path(directory) / "bot-precheck-prs.json"
            before = path.read_text()
            code, err = self.main(directory, run=fake({"--state open": RuntimeError("gh failed")}))
            self.assertEqual(code, 0)
            self.assertIn("gh failed", err)
            self.assertEqual(path.read_text(), before)

    def test_main_corrupt_state_wakes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bot-precheck-prs.json"
            path.write_text("{not json")
            code, err = self.main(directory)
            self.assertEqual(code, 0)
            self.assertTrue(err)
            self.assertEqual(path.read_text(), "{not json")

    def test_main_unknown_mode_wakes(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.main(directory, "nope")[0], 0)


if __name__ == "__main__":
    unittest.main()
