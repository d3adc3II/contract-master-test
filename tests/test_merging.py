import unittest
from contextlib import contextmanager
from unittest import mock

from contract_master import github, github_app, merging
from contract_master.contracts import ContractError, ProviderError
from support import B, C, FakeApp

REPO = "https://github.com/example/repo"


def run(id_, name, status="completed", conclusion="success"):
    return {"id": id_, "name": name, "status": status, "conclusion": conclusion, "head_sha": B}


class FakeDoubleTests(unittest.TestCase):
    def test_fake_reader_reads_runs_and_statuses_on_the_commit(self):
        app = FakeApp()
        app.create_check(B, "summary")
        app.runs.append(dict(run(50, "tests", conclusion="failure")))
        app.statuses.append({"context": "legacy", "state": "pending", "sha": B})
        app.statuses.append({"context": "other", "state": "failure", "sha": "c" * 40})
        self.assertEqual(github.RepoReads(REPO, app.get).checks(B), {"pending": ["legacy"], "failed": ["tests"],
                                                                         "failed_sources": []})
        self.assertEqual(app.runs[0]["name"], "codex-verification")

    def test_fake_pull_defaults_to_clean(self):
        app = FakeApp()
        app.pulls[1] = {"number": 1, "head": {"sha": B}}
        self.assertEqual(app.reads.pull(1).mergeable_state, "clean")
        app.pulls[1]["mergeable_state"] = "blocked"
        self.assertEqual(app.reads.pull(1).mergeable_state, "blocked")


IDENTITY = {"login": "codex-bot[bot]", "type": "Bot"}


class Hooks:
    """Records what the routine asks each path to do."""
    def __init__(self):
        self.calls, self.open = [], False

    def guard(self, pull):
        self.calls.append(("guard", pull.head_sha))
        if pull.head_sha != B:  # both real paths reset and raise on a moved head
            raise ContractError("PR head moved; verify again")

    @contextmanager
    def authorize(self):
        self.open = True
        try:
            yield
        finally:
            self.open = False

    def intent(self, step):
        self.calls.append(("intent", step))

    def step(self, name, value):
        self.calls.append(("step", name))

    def stop(self, reason):
        self.calls.append(("stop", reason))

    def wait(self, reason):
        self.calls.append(("wait", reason))

    def recorded(self, kind):
        return [c[1] for c in self.calls if c[0] == kind]


class RunTests(unittest.TestCase):
    def setUp(self):
        self.app = FakeApp()
        self.app.pulls[1] = {"number": 1, "state": "open", "merged": False, "draft": False,
                             "head": {"sha": B, "ref": "task/one"}, "base": {"ref": "main"},
                             "user": {"login": "coordinator", "type": "User"}}
        self.hooks = Hooks()
        self.now, self.sleeps, self.on_sleep = 0.0, 0, None

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.assertFalse(self.hooks.open, "slept inside a provider write")
        self.now += seconds
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep(self.sleeps)

    def run_merge(self):
        return merging.run(self.app, github.RepoReads(REPO, self.app.get), self.hooks, number=1, head=B,
                           identity=IDENTITY, author="antigravity", summary="verified",
                           clock=self.clock, sleep=self.sleep)

    def merges(self):
        return [w for w in self.app.writes if w[0] == "merge"]

    def set_state(self, state):
        self.app.pulls[1]["mergeable_state"] = state

    def test_clean_pr_merges_once(self):
        self.assertEqual(self.run_merge(), {"outcome": "merged"})
        self.assertEqual([w[0] for w in self.app.writes], ["check", "approve", "merge"])
        self.assertEqual(self.hooks.recorded("step"), ["check", "approved"])
        self.assertEqual(self.hooks.recorded("intent"), ["check", "approve", "merge"])
        self.assertEqual(self.sleeps, 0)

    def test_check_race_405_then_clean_merges_on_the_retry(self):
        self.app.fail["merge"] = github_app.GitHubWriteError(
            405, "Required status check \"codex-verification\" is expected.")
        self.assertEqual(self.run_merge(), {"outcome": "merged"})
        self.assertEqual(len(self.merges()), 1)
        self.assertEqual(self.hooks.recorded("stop"), [])
        self.assertEqual(self.sleeps, 1)

    def test_blocked_for_two_polls_then_clean_merges(self):
        self.set_state("blocked")
        self.on_sleep = lambda n: n == 2 and self.set_state("clean")
        self.assertEqual(self.run_merge(), {"outcome": "merged"})
        self.assertEqual(self.sleeps, 2)

    def test_blocked_with_a_failed_check_stops_at_the_deadline(self):
        self.set_state("blocked")
        self.app.required = ["tests"]
        self.app.runs.append(run(90, "tests", conclusion="failure"))
        with self.assertRaises(ContractError) as caught:
            self.run_merge()
        self.assertIn("escalate", str(caught.exception))
        self.assertEqual(self.hooks.recorded("stop"), ["Required check failed: tests"])
        self.assertEqual(self.merges(), [])
        self.assertGreaterEqual(self.now, 60)
        self.assertLessEqual(self.now, 65)

    def test_optional_failure_with_a_required_check_not_reported_waits(self):
        self.set_state("blocked")
        self.app.required = ["tests"]
        self.app.runs.append(run(90, "lint", conclusion="failure"))
        self.assertEqual(self.run_merge()["outcome"], "waiting")
        self.assertEqual(self.hooks.recorded("stop"), [])

    def test_required_failure_stops_even_with_an_optional_check_pending(self):
        self.set_state("blocked")
        self.app.required = ["tests"]
        self.app.runs.append(run(90, "tests", conclusion="failure"))
        self.app.runs.append(run(91, "slow-optional", status="queued", conclusion=None))
        with self.assertRaises(ContractError):
            self.run_merge()
        self.assertEqual(self.hooks.recorded("stop"), ["Required check failed: tests"])

    def test_a_bound_required_check_stops_only_on_its_apps_failure(self):
        bound = ("tests", 15368)
        own = dict(run(90, "tests", conclusion="failure"), app={"id": 15368})
        other = dict(run(90, "tests", conclusion="failure"), app={"id": 99})
        status = {"context": "tests", "state": "failure", "sha": B}
        for required, runs, statuses, stops in (([bound], [own], [], True), ([bound], [other], [], False),
                                                ([bound], [], [status], False), (["tests"], [other], [], True),
                                                (["tests"], [], [status], True)):
            with self.subTest(required=required, runs=runs, statuses=statuses):
                self.setUp()
                self.set_state("blocked")
                self.app.required, self.app.statuses = required, statuses
                self.app.runs.extend(runs)
                if stops:
                    with self.assertRaises(ContractError):
                        self.run_merge()
                    self.assertEqual(self.hooks.recorded("stop"), ["Required check failed: tests"])
                else:
                    self.assertEqual(self.run_merge()["outcome"], "waiting")
                    self.assertEqual(self.hooks.recorded("stop"), [])

    def test_a_stale_required_check_stops(self):
        self.set_state("blocked")
        self.app.required = ["tests"]
        self.app.runs.append(run(90, "tests", conclusion="stale"))
        with self.assertRaises(ContractError):
            self.run_merge()
        self.assertEqual(self.hooks.recorded("stop"), ["Required check failed: tests"])

    def test_unknown_required_checks_never_escalate(self):
        self.set_state("blocked")
        self.app.runs.append(run(90, "tests", conclusion="failure"))
        self.assertEqual(self.run_merge()["outcome"], "waiting")

    def test_deadline_starts_when_the_run_starts(self):
        self.set_state("blocked")
        original = self.app.approve

        def slow_approve(number, commit, body):
            self.now += 58
            original(number, commit, body)

        self.app.approve = slow_approve
        self.assertEqual(self.run_merge()["outcome"], "waiting")
        self.assertLessEqual(self.now, 60)

    def test_refusal_then_head_move_reaches_the_guard(self):
        calls = []

        def refuse(number, commit, method="squash"):
            calls.append(commit)
            if len(calls) == 2:
                self.app.pulls[1]["head"]["sha"] = C
                raise github_app.GitHubWriteError(409, "Head branch was modified")
            raise github_app.GitHubWriteError(405, "Required status check is expected")

        self.app.merge = refuse
        with self.assertRaises(ContractError):
            self.run_merge()
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.hooks.recorded("guard")[-1], C)
        self.assertEqual(self.hooks.recorded("stop"), [])

    def test_failed_and_pending_checks_wait(self):
        self.set_state("blocked")
        self.app.runs.append(run(90, "optional", conclusion="failure"))
        self.app.runs.append(run(91, "required", status="queued", conclusion=None))
        result = self.run_merge()
        self.assertEqual(result["outcome"], "waiting")
        self.assertEqual(self.hooks.recorded("wait"), [result["reason"]])
        self.assertEqual(self.hooks.recorded("stop"), [])
        self.assertEqual(self.merges(), [])

    def test_unknown_until_the_deadline_waits_even_with_a_failure(self):
        self.set_state("unknown")
        self.app.runs.append(run(90, "tests", conclusion="failure"))
        self.assertEqual(self.run_merge()["outcome"], "waiting")

    def test_unstable_merges(self):
        self.set_state("unstable")
        self.app.runs.append(run(90, "optional", conclusion="failure"))
        self.assertEqual(self.run_merge(), {"outcome": "merged"})

    def test_unmergeable_states_stop_without_merging(self):
        for state in ("dirty", "behind", "draft", "something-new"):
            with self.subTest(state=state):
                self.setUp()
                if state == "draft":
                    self.app.pulls[1]["draft"] = True
                else:
                    self.set_state(state)
                with self.assertRaises(ContractError):
                    self.run_merge()
                self.assertEqual(len(self.hooks.recorded("stop")), 1)
                self.assertEqual(self.merges(), [])

    def test_second_refusal_while_mergeable_stops(self):
        calls = []

        def refuse(number, commit, method="squash"):
            calls.append(commit)
            raise github_app.GitHubWriteError(422, "Merge method not allowed")

        self.app.merge = refuse
        with self.assertRaises(ContractError):
            self.run_merge()
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.hooks.recorded("stop")), 1)

    def test_a_write_that_landed_with_an_unreadable_answer_is_not_repeated(self):
        for name in ("create_check", "approve", "merge"):
            with self.subTest(name):
                self.setUp()
                write = getattr(self.app, name)

                def cut_off(*args, **kwargs):
                    setattr(self.app, name, write)
                    write(*args, **kwargs)
                    raise ProviderError("GitHub request failed: IncompleteRead")

                setattr(self.app, name, cut_off)
                with self.assertRaises(ProviderError):
                    self.run_merge()
                self.assertEqual(self.hooks.recorded("stop"), [])  # a stop is final; this must be retried
                self.assertEqual(self.run_merge(), {"outcome": "merged"})
                self.assertEqual([w[0] for w in self.app.writes], ["check", "approve", "merge"])

    def test_other_errors_propagate(self):
        self.app.fail["merge"] = github_app.GitHubWriteError(500, "Server error")
        with self.assertRaises(github_app.GitHubWriteError):
            self.run_merge()
        self.assertEqual(self.hooks.recorded("stop"), [])

    def test_existing_verification_check_skips_create_and_other_names_do_not(self):
        self.app.runs.append(dict(run(90, "codex-verification"), app={"id": self.app.app_id}))
        self.run_merge()
        self.assertEqual([w[0] for w in self.app.writes], ["approve", "merge"])
        self.setUp()
        self.app.runs.append(dict(run(90, "something-else"), app={"id": self.app.app_id}))
        self.run_merge()
        self.assertEqual([w[0] for w in self.app.writes], ["check", "approve", "merge"])

    def test_merged_at_the_head_returns_merged_without_writes(self):
        self.app.pulls[1].update(merged=True, state="closed")
        self.assertEqual(self.run_merge(), {"outcome": "merged"})
        self.assertEqual(self.app.writes, [])

    def test_merged_at_another_head_stops(self):
        self.app.pulls[1].update(merged=True, state="closed")
        self.app.pulls[1]["head"]["sha"] = C
        with self.assertRaises(ContractError) as caught:
            self.run_merge()
        self.assertIn("not verified", str(caught.exception))
        self.assertEqual(self.app.writes, [])

    def test_refusals_before_writes(self):
        cases = {
            "wrong app": lambda: setattr(self.app, "login", "other[bot]"),
            "own PR": lambda: self.app.pulls[1].update(user={"login": "codex-bot[bot]", "type": "Bot"}),
            "veto": lambda: self.app.review_list.append(
                {"user": {"login": "person", "type": "User"}, "state": "CHANGES_REQUESTED", "commit_id": B}),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                self.setUp()
                arrange()
                with self.assertRaises(ContractError):
                    self.run_merge()
                self.assertEqual(self.app.writes, [])
        self.assertEqual(self.hooks.recorded("stop"), ["A human requested changes"])

    def test_veto_during_the_wait_stops(self):
        self.set_state("blocked")
        self.on_sleep = lambda n: n == 1 and self.app.review_list.append(
            {"user": {"login": "person", "type": "User"}, "state": "CHANGES_REQUESTED", "commit_id": B})
        with self.assertRaises(ContractError):
            self.run_merge()
        self.assertEqual(self.hooks.recorded("stop"), ["A human requested changes"])
        self.assertEqual(self.merges(), [])

    def test_guard_runs_on_every_read(self):
        self.set_state("blocked")
        self.on_sleep = lambda n: n == 2 and self.set_state("clean")
        self.run_merge()
        self.assertGreaterEqual(len(self.hooks.recorded("guard")), 3)


if __name__ == "__main__":
    unittest.main()
