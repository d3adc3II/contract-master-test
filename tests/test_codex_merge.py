import argparse
from unittest import mock
from contract_master import __main__ as cli, github_app
from contract_master.contracts import ContractError, ProviderError
from support import WorkflowFixture, FakeApp, A, B, C


def writes(app, kind):
    return [w for w in app.writes if w[0] == kind]


class OpenPullRequestTests(WorkflowFixture):
    def ready(self):
        self.start(); self.implement()
        self.app = FakeApp()

    def test_pushes_and_opens_with_status_neutral_link(self):
        self.ready()
        record = self.manager.open_pr(self.task_id, self.token, self.app)
        self.assertEqual(record["number"], 1)
        self.assertEqual(writes(self.app, "push"), [("push", B, "task/one")])
        body = writes(self.app, "open")[0][3]
        self.assertTrue(body.startswith("Related to TEST-1"))
        self.assertNotRegex(body, r"(?i)\b(fix(es)?|close[sd]?|resolve[sd]?)\b")
        self.assertEqual(self.manager.task(self.task_id)["pull_request"]["url"], "https://github.com/example/repo/pull/1")

    def test_rerun_reuses_pr_without_new_writes(self):
        self.ready()
        self.manager.open_pr(self.task_id, self.token, self.app)
        before = list(self.app.writes)
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.assertEqual(self.app.writes, before)

    def test_refuses_branch_with_issue_identifier_and_closed_pr(self):
        self.ready()
        with self.manager.store.transaction() as db:
            task = self.manager.store.task(db, self.task_id)
            task["branch"] = "task/test-1-parser"
            self.manager.store.save(db, task)
        with self.assertRaises(ContractError): self.manager.open_pr(self.task_id, self.token, self.app)
        self.assertEqual(self.app.writes, [])
        with self.manager.store.transaction() as db:
            task = self.manager.store.task(db, self.task_id)
            task["branch"] = "task/one"
            self.manager.store.save(db, task)
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.app.pulls[1]["state"] = "closed"
        with self.assertRaises(ContractError): self.manager.open_pr(self.task_id, self.token, self.app)

    def test_rerun_after_merge_records_existing_pr(self):
        self.ready()
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.app.pulls[1].update(state="closed", merged_at="2026-10-29T00:00:00Z")
        before = list(self.app.writes)
        self.assertEqual(self.manager.open_pr(self.task_id, self.token, self.app)["number"], 1)
        self.assertEqual(self.app.writes, before)

    def test_not_before_an_output_commit(self):
        self.start()
        with self.assertRaises(ContractError): self.manager.open_pr(self.task_id, self.token, FakeApp())


class CodexMergeTests(WorkflowFixture):
    def ready(self, opener=("coordinator", "User"), author="codex"):
        self.start(); self.implement()
        self.app = FakeApp(opener=opener)
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.manager.verify(self.task_id, self.token, dict(self.verification(), author=author))

    def merge(self):
        return self.manager.codex_merge(self.task_id, self.token, self.app, self.app.get)

    def test_checks_approves_merges_exact_commit_then_completes(self):
        self.ready()
        receipt = self.merge()
        self.assertEqual([w[0] for w in self.app.writes[-3:]], ["check", "approve", "merge"])
        self.assertEqual(writes(self.app, "merge"), [("merge", 1, B)])
        self.assertEqual(receipt["merger"], "codex-bot[bot]")
        self.assertEqual(self.app.texts[-1], ("approve", "Independent verification (Codex) passed for " + B))
        self.assertTrue(self.app.texts[-2][1].startswith("Codex verified " + B + " for " + self.task_id + ". "))
        self.assertEqual(self.app.texts[-2][2], "codex")
        task = self.manager.task(self.task_id)
        self.assertEqual(task["merge_steps"], {"check": B, "approved": B, "merged": B})
        evidence = self.completion(confirm=False)
        evidence["pr_url"] = "https://github.com/example/repo/pull/1"
        self.manager.complete(self.task_id, self.token, evidence)
        self.assertEqual(self.manager.task(self.task_id)["phase"], "done")

    def test_antigravity_verification_keeps_its_existing_wording(self):
        self.ready(author="antigravity")
        self.merge()
        check, approval = self.app.texts[-2:]
        self.assertTrue(check[1].startswith("Antigravity verified " + B + " for " + self.task_id + ". "))
        self.assertEqual(check[2], "antigravity")
        self.assertEqual(approval, ("approve", "Independent verification (Antigravity) passed for " + B))

    def test_rerun_after_each_crash_point_never_duplicates(self):
        for point in ("approve", "merge"):
            with self.subTest(point=point):
                self.setUp(); self.ready()
                self.app.fail[point] = ProviderError("connection reset")
                with self.assertRaises(ProviderError): self.merge()
                self.merge()
                self.assertEqual(len(writes(self.app, "check")), 1)
                self.assertEqual(len(writes(self.app, "approve")), 1)
                self.assertEqual(len(writes(self.app, "merge")), 1)

    def test_unreadable_pr_is_refused_with_nothing_saved(self):
        for broken in ({"head": None}, {"user": None}):
            with self.subTest(broken=broken):
                self.setUp()
                self.ready()
                self.app.pulls[1].update(broken)
                with self.assertRaisesRegex(ProviderError, "unreadable"):
                    self.merge()
                task = self.manager.task(self.task_id)
                self.assertEqual((task["phase"], task["verification"]["verdict"]), ("awaiting_review", "pass"))
                self.assertEqual(task.get("merge_steps") or {}, {})
                self.assertEqual(self.app.writes[-1][0], "open")

    def test_rerun_after_merge_only_confirms(self):
        self.ready()
        def down(path): raise ProviderError("GitHub read failed")
        with self.assertRaises(ProviderError):
            self.manager.codex_merge(self.task_id, self.token, self.app, down)
        self.merge()
        self.assertEqual(len(writes(self.app, "merge")), 1)

    def test_moved_head_returns_to_verification(self):
        self.ready()
        self.app.pulls[1]["head"]["sha"] = C
        with self.assertRaises(ContractError): self.merge()
        task = self.manager.task(self.task_id)
        self.assertEqual((task["phase"], task["output_commit"]), ("verifying", C))
        self.assertEqual(writes(self.app, "merge"), [])

    def test_refusals_make_no_writes(self):
        cases = {
            "own PR": lambda: self.ready(opener=("codex-bot[bot]", "Bot")),
            "human veto": lambda: (self.ready(), self.app.review_list.append(
                {"user": {"login": "person", "type": "User"}, "state": "CHANGES_REQUESTED", "commit_id": A})),
            "wrong app": lambda: (self.ready(), setattr(self.app, "login", "other-bot[bot]")),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                self.setUp(); arrange()
                before = list(self.app.writes)
                with self.assertRaises(ContractError): self.merge()
                self.assertEqual(self.app.writes, before)

    def test_needs_open_pr_and_passing_verdict(self):
        self.start(); self.implement()
        self.manager.verify(self.task_id, self.token, self.verification())
        self.app = FakeApp()
        with self.assertRaises(ContractError): self.merge()
        self.setUp(); self.start(); self.implement()
        self.app = FakeApp()
        with self.assertRaises(ContractError): self.merge()  # still verifying: phase gate

    def waiting_merge(self):
        clock = {"now": 0.0}

        def sleep(seconds):
            clock["now"] += seconds

        return self.manager.codex_merge(self.task_id, self.token, self.app, self.app.get,
                                        clock=lambda: clock["now"], sleep=sleep)

    def test_check_race_405_merges_without_escalation(self):
        self.ready()
        self.app.fail["merge"] = github_app.GitHubWriteError(
            405, "Required status check \"codex-verification\" is expected.")
        receipt = self.waiting_merge()
        self.assertEqual(receipt["merger"], "codex-bot[bot]")
        steps = self.manager.task(self.task_id)["merge_steps"]
        self.assertEqual(steps, {"check": B, "approved": B, "merged": B})

    def test_failed_required_check_stops(self):
        self.ready()
        self.app.pulls[1]["mergeable_state"] = "blocked"
        self.app.required = ["tests"]
        self.app.runs.append({"id": 90, "name": "tests", "head_sha": B, "status": "completed",
                              "conclusion": "failure", "app": {"id": 1}})
        with self.assertRaises(ContractError) as caught: self.waiting_merge()
        self.assertIn("escalate", str(caught.exception))
        task = self.manager.task(self.task_id)
        self.assertEqual(task["merge_steps"]["stopped"], "Required check failed: tests")
        self.assertEqual(task["phase"], "awaiting_review")
        self.assertEqual(writes(self.app, "merge"), [])

    def test_status_only_failure_stops(self):
        self.ready()
        self.app.pulls[1]["mergeable_state"] = "blocked"
        self.app.required = ["ci/legacy"]
        self.app.statuses.append({"context": "ci/legacy", "state": "failure", "sha": B})
        with self.assertRaises(ContractError): self.waiting_merge()
        self.assertEqual(self.manager.task(self.task_id)["merge_steps"]["stopped"],
                         "Required check failed: ci/legacy")

    def test_pending_check_waits_then_next_call_merges(self):
        self.ready()
        self.app.pulls[1]["mergeable_state"] = "blocked"
        self.app.statuses.append({"context": "ci/legacy", "state": "pending", "sha": B})
        result = self.waiting_merge()
        self.assertTrue(result["waiting"])
        self.assertIn("ci/legacy", result["reason"])
        task = self.manager.task(self.task_id)
        self.assertEqual(task["phase"], "awaiting_review")
        self.assertEqual(task["merge_steps"]["waiting"], result["reason"])
        self.assertNotIn("stopped", task["merge_steps"])
        self.app.pulls[1]["mergeable_state"] = "clean"
        self.waiting_merge()
        self.assertEqual(self.manager.task(self.task_id)["merge_steps"], {"check": B, "approved": B, "merged": B})
        self.assertEqual(len(writes(self.app, "check")), 1)
        self.assertEqual(len(writes(self.app, "approve")), 1)

    def test_refusal_then_head_move_returns_task_to_verification(self):
        self.ready()
        calls = []

        def refuse(number, commit, method="squash"):
            calls.append(commit)
            if len(calls) == 2:
                self.app.pulls[1]["head"]["sha"] = C
                raise github_app.GitHubWriteError(409, "Head branch was modified")
            raise github_app.GitHubWriteError(405, "Required status check is expected")

        self.app.merge = refuse
        with self.assertRaises(ContractError): self.waiting_merge()
        task = self.manager.task(self.task_id)
        self.assertEqual((task["phase"], task["output_commit"]), ("verifying", C))
        self.assertNotIn("stopped", task["merge_steps"])

    def test_merged_at_unverified_head_stops(self):
        self.ready()
        self.app.pulls[1].update(merged=True, state="closed")
        self.app.pulls[1]["head"]["sha"] = C
        with self.assertRaises(ContractError) as caught: self.merge()
        self.assertIn("not verified", str(caught.exception))
        task = self.manager.task(self.task_id)
        self.assertEqual(task["merge_steps"]["stopped"], "PR merged at a head that was not verified")
        self.assertEqual(task["output_commit"], B)
        self.assertEqual(writes(self.app, "check"), [])

    def test_observe_head_clears_merge_steps(self):
        self.ready()
        self.app.pulls[1]["mergeable_state"] = "blocked"
        self.waiting_merge()
        self.assertIn("waiting", self.manager.task(self.task_id)["merge_steps"])
        self.manager.observe_head(self.task_id, self.token, C)
        self.assertEqual(self.manager.task(self.task_id)["merge_steps"], {})

    def test_revision_during_provider_read_blocks_approval_and_merge(self):
        self.ready()
        original = self.app.get

        def changed(path):
            if "/check-runs" in path:
                self.manager.invalidate_issue(self.issue["issue_id"], "Scope changed")
            return original(path)

        self.app.get = changed
        with self.assertRaises(ContractError):
            self.merge()
        self.assertEqual(writes(self.app, "approve"), [])
        self.assertEqual(writes(self.app, "merge"), [])

    def test_late_head_move_returns_task_to_verification_on_the_observed_head(self):
        self.ready()
        original = self.app.get

        def changed(path):
            if "/check-runs" in path:
                self.app.pulls[1]["head"]["sha"] = C
            return original(path)

        self.app.get = changed
        with self.assertRaises(ContractError):
            self.merge()
        task = self.manager.task(self.task_id)
        self.assertEqual((task["phase"], task["output_commit"]), ("verifying", C))
        self.assertIsNone(task["verification"])
        self.assertIsNone(task.get("merge_receipt"))
        self.assertEqual(writes(self.app, "approve"), [])
        self.assertEqual(writes(self.app, "merge"), [])

    def test_retargeted_task_pr_blocks_provider_writes(self):
        self.ready()
        self.app.pulls[1]["base"]["ref"] = "release"
        before = list(self.app.writes)
        with self.assertRaises(ContractError):
            self.merge()
        self.assertEqual(self.app.writes, before)

    def test_revision_after_approval_preserves_receipt_but_prevents_merge(self):
        self.ready()
        original = self.manager._merge_step

        def changed(task_id, token, step, value):
            original(task_id, token, step, value)
            if step == "approved":
                self.manager.invalidate_issue(self.issue["issue_id"], "Scope changed")

        self.manager._merge_step = changed
        with self.assertRaises(ContractError):
            self.merge()
        self.assertEqual(writes(self.app, "approve"), [("approve", 1, B)])
        self.assertEqual(writes(self.app, "merge"), [])
        self.assertEqual(self.manager.task(self.task_id)["merge_steps"]["approved"], B)


class CommandTests(WorkflowFixture):
    def args(self, command, live=False):
        return argparse.Namespace(command=command, task=self.task_id, token=self.token, live=live)

    def test_dry_run_reports_without_writes_and_live_needs_gates(self):
        self.start(); self.implement()
        for command, handler in (("open-pr", cli.open_pr), ("codex-merge", cli.codex_merge)):
            result = handler(self.manager, self.registry, self.args(command))
            self.assertTrue(result["dry_run"])
            self.assertTrue(result["blockers"])
            with self.assertRaises(ContractError):
                handler(self.manager, self.registry, self.args(command, live=True))
        self.assertNotIn("pull_request", self.manager.task(self.task_id))

    def test_each_closed_gate_alone_stops_a_live_write_before_a_client_exists(self):
        self.start(); self.implement()
        repo = self.registry["repositories"]["example/repo"]
        gates = {"automation": (False, True, []), "audit": (True, False, []), "blocker": (True, True, ["no App"])}
        for command, handler in (("open-pr", cli.open_pr), ("codex-merge", cli.codex_merge)):
            for gate, (automation, audited, problems) in gates.items():
                self.registry["automation_enabled"], repo["merge_gate_audited"] = automation, audited
                with self.subTest(command=command, gate=gate), \
                        mock.patch.object(cli.github_app, "problems", return_value=problems), \
                        mock.patch.object(cli.github_app, "RepoApp") as client:
                    with self.assertRaises(ContractError) as caught:
                        handler(self.manager, self.registry, self.args(command, live=True))
                    self.assertIn("Live GitHub writes are not enabled", str(caught.exception))
                    client.assert_not_called()
