"""Refusals of the task operations, by message and order, and the outbox keys intake writes (D3S-294)."""
import json
import time
import unittest
from unittest import mock

from contract_master import context
from contract_master.contracts import ContractError, digest
from contract_master.store import Store
from contract_master.turns import DEFAULT_MINUTES, TurnLease
from support import FakeApp, WorkflowFixture, A, B, C


class RefusalFixture(WorkflowFixture):
    def edit(self, **changes):
        """Put the stored task in a state its own operations would not leave it in."""
        with self.manager.store.transaction() as db:
            task = Store.task(db, self.task_id)
            task.update(changes)
            Store.save(db, task)

    def refused(self, message, operation, *args, **kwargs):
        """The operation is refused with this message and leaves the stored task as it was."""
        before = self.manager.task(self.task_id)
        with self.assertRaisesRegex(ContractError, message):
            operation(self.task_id, self.token, *args, **kwargs)
        self.assertEqual(self.manager.task(self.task_id), before)


class IntakeTests(RefusalFixture):
    def comments(self):
        with self.manager.store.transaction(write=False) as db:
            return [(row["key"], json.loads(row["payload"])["body"])
                    for row in db.execute("SELECT key, payload FROM outbox ORDER BY sequence")]

    def test_held_issue_gets_one_comment_keyed_by_material_and_reason(self):
        # A changed key would send every held issue its comment again.
        issue = dict(self.issue, dependencies=["dep-2", "dep-1"])
        reason = "Blocked dependencies: dep-2, dep-1"
        material = {"issue_id": "issue-1", "repo_id": "example/repo", "base_commit": A, "goal": "Correct the parser",
                    "allowed_scope": ["src", "tests"], "acceptance_criteria": ["Reject malformed input"],
                    "required_checks": ["unit"]}
        for _ in range(2):
            self.assertEqual(self.manager.intake(issue),
                             {"issue": "TEST-1", "queued": False, "reason": reason})
        self.assertEqual(self.comments(), [("triage:" + digest([material, reason]), "TRIAGE: " + reason)])

    def test_eligible_issue_gets_a_task_named_by_its_revision(self):
        task_id = self.manager.intake(self.issue)["task_id"]
        revision = self.manager.task(task_id)["revision"]
        self.assertEqual(task_id, "task-" + digest(["issue-1", revision])[:24])
        self.assertEqual(self.comments(), [(task_id + ":triage", "TRIAGE: eligible; Claude planning. " + task_id)])

    def test_active_task_records_the_hold_and_reports_the_revision_first(self):
        task_id = self.manager.intake(self.issue)["task_id"]
        held = dict(self.issue, dependencies=["dep-1"], updated_at="2026-10-25T01:00:00.000Z")
        self.assertEqual(self.manager.intake(held)["reason"], "Blocked dependencies: dep-1")
        task = self.manager.task(task_id)
        self.assertEqual((task["blocked"], task["needs_replan"], task["issue"]),
                         ("Blocked dependencies: dep-1", False, held))
        changed = dict(held, goal="Another goal", updated_at="2026-10-25T02:00:00.000Z")
        self.assertEqual(self.manager.intake(changed)["reason"],
                         "Material revision: settle current worker, then replan")
        task = self.manager.task(task_id)
        self.assertEqual((task["blocked"], task["needs_replan"], task["issue"]),
                         ("Blocked dependencies: dep-1", True, held))


class DependencyTests(RefusalFixture):
    def test_unknown_status_is_refused(self):
        with self.assertRaisesRegex(ContractError, "Unknown dependency status"):
            self.manager.dependency("dep-1", "paused", "2026-10-25T00:00:00.000Z")


class OwnershipTests(RefusalFixture):
    def test_claim_returns_the_token_to_the_same_owner_and_workspace_only(self):
        self.start()
        workspace = self.root / "workspace"
        self.assertEqual(self.manager.claim(self.task_id, "coordinator", workspace, "task/one"), self.token)
        for owner, place in (("other", workspace), ("coordinator", self.root / "elsewhere")):
            with self.subTest(owner=owner, place=place.name):
                with self.assertRaisesRegex(ContractError, "never steal"):
                    self.manager.claim(self.task_id, owner, place, "task/one")
        self.edit(phase="done")
        for owner in ("coordinator", "other"):
            with self.assertRaisesRegex(ContractError, "Task is settled"):
                self.manager.claim(self.task_id, owner, workspace, "task/one")

    def test_unmet_dependency_is_reported_before_the_block(self):
        self.issue["dependencies"] = ["dep-1"]
        self.manager.dependency("dep-1", "done", "2026-10-25T00:00:00.000Z")
        self.start()
        self.edit(blocked="Held")
        self.refused("blocked or requires replanning", self.manager.prepare_dispatch, self.runner)
        self.manager.dependency("dep-1", "open", "2026-10-25T01:00:00.000Z")
        self.refused("Dependency no longer permits", self.manager.prepare_dispatch, self.runner)


class PlanTests(RefusalFixture):
    def replan(self, **policy):
        """Back in planning after the first plan, so the next one must be revision 2."""
        self.start()
        self.edit(phase="planning", policy=dict(self.manager.task(self.task_id)["policy"], **policy))
        return dict(self.plan, revision=2)

    def test_context_must_come_from_a_reviewed_commit(self):
        self.replan()
        self.refused("Unreviewed master commit", self.manager.pin_context, dict(self.reference, source_commit=A))

    def test_pinned_context_is_never_replaced(self):
        self.replan()
        (self.master / "AGENTS.md").write_text("Another reviewed version.\n")
        self.git("commit", "-qam", "Second reviewed fixture")
        commit = self.git("rev-parse", "HEAD").strip()
        self.registry["reviewed_master_commits"].append(commit)
        other = context.build(self.master, commit, ["AGENTS.md"], self.root / "context", [commit])
        self.refused("Retries retain original context", self.manager.pin_context, other)
        self.manager.pin_context(self.task_id, self.token, self.reference)

    def test_plan_revision_must_be_the_next_one(self):
        plan = self.replan()
        for revision in (1, 3):
            with self.subTest(revision=revision):
                self.refused("Plan revision mismatch", self.manager.record_plan, dict(plan, revision=revision))
        self.manager.record_plan(self.task_id, self.token, plan)

    def test_installed_dependency_needs_documentation_of_its_version(self):
        plan = self.replan(dependency_versions={"/example/library": "2.0"})
        source = {"library_id": "/example/library", "version": "2.0", "links": ["https://example.invalid/docs"],
                  "notes": "Parser options"}
        for sources in ([], [dict(source, version="1.0")], [dict(source, library_id="/example/other")]):
            with self.subTest(sources=sources):
                self.refused("Context7 documentation", self.manager.record_plan,
                             dict(plan, documentation_sources=sources))
        self.manager.record_plan(self.task_id, self.token, dict(plan, documentation_sources=[source]))


class DispatchTests(RefusalFixture):
    def test_runner_must_be_the_registered_one(self):
        self.start()
        self.refused("not registered for this repository", self.manager.prepare_dispatch,
                     dict(self.runner, id="deepseek-other"))

    def test_third_attempt_is_refused(self):
        self.start()
        self.edit(attempt=2)
        self.refused("attempt limit", self.manager.prepare_dispatch, self.runner)

    def test_each_closed_gate_alone_refuses_a_live_dispatch(self):
        gates = {"automation": lambda repo, runner: self.registry.update(automation_enabled=False),
                 "runner disabled": lambda repo, runner: runner.update(enabled=False),
                 "runner simulated": lambda repo, runner: runner.update(mode="simulated"),
                 "merge gate": lambda repo, runner: repo.update(merge_gate_audited=False),
                 "merge identity": lambda repo, runner: repo.pop("merge_identity")}
        for name, close in dict(gates, none=None).items():
            with self.subTest(name):
                self.setUp()
                repo, live = self.registry["repositories"]["example/repo"], dict(self.runner, mode="live", enabled=True)
                self.registry["automation_enabled"] = repo["merge_gate_audited"] = True
                if close:
                    close(repo, live)
                self.start()
                if close:
                    self.refused("Live activation gates", self.manager.prepare_dispatch, live, live=True)
                else:
                    self.manager.prepare_dispatch(self.task_id, self.token, live, live=True)


    def test_registry_without_the_automation_gate_stops_a_simulation_too(self):
        self.start()
        before = self.manager.task(self.task_id)
        del self.registry["automation_enabled"]
        with self.assertRaises(KeyError):
            self.manager.prepare_dispatch(self.task_id, self.token, self.runner)
        self.assertEqual(self.manager.task(self.task_id), before)


class ImplementationTests(RefusalFixture):
    def dispatched(self):
        """A dispatched task whose implementation report is ready in `self.result` but not recorded."""
        self.start(); self.implement()
        self.edit(phase="implementing", output_commit=None, implementation=None)

    def test_report_must_be_for_this_attempt_plan_and_commit(self):
        self.dispatched()
        check = self.checks(B)[0]
        for message, changes in (("Report plan mismatch", {"plan_revision": 2}),
                                 ("Stale implementation attempt", {"attempt": 2}),
                                 ("Required check set differs", {"tests": [dict(check, id="other")]}),
                                 ("Required check set differs", {"tests": [check, dict(check, evidence="Run again")]}),
                                 ("exact recorded commit", {"tests": self.checks(C)})):
            with self.subTest(changes=changes):
                self.refused(message, self.manager.implementation, dict(self.result, **changes))
        self.manager.implementation(self.task_id, self.token, self.result)

    def test_failed_checks_are_recorded_for_the_verifier(self):
        self.dispatched()
        self.manager.implementation(self.task_id, self.token, dict(self.result, tests=self.checks(B, passed=False)))
        self.assertEqual(self.manager.task(self.task_id)["phase"], "verifying")


class VerifyTests(RefusalFixture):
    def test_each_criterion_needs_exactly_one_evidence_entry(self):
        self.start(); self.implement()
        one = self.verification()["acceptance_evidence"][0]
        for evidence in ([dict(one, criterion="Another criterion")], [one, dict(one, evidence="Read again")]):
            with self.subTest(evidence=evidence):
                self.refused("Every acceptance criterion", self.manager.verify,
                             dict(self.verification(), acceptance_evidence=evidence))

    def test_evidence_is_judged_before_the_verdict(self):
        self.start(); self.implement()
        bad = dict(self.verification(passed=False), verdict="pass")
        self.refused("Passing verdict conflicts", self.manager.verify, bad)
        bad["acceptance_evidence"][0]["criterion"] = "Another criterion"
        self.refused("Every acceptance criterion", self.manager.verify, bad)


class OpenPullRequestTests(RefusalFixture):
    def ready(self):
        self.start(); self.implement()
        self.app = FakeApp()

    def open(self):
        return self.manager.open_pr(self.task_id, self.token, self.app)

    def test_task_without_a_publishable_commit_or_branch_writes_nothing(self):
        cases = {"No output commit": {"output_commit": None}, "must be task/": {"branch": "feature/one"},
                 "must be task/\\.\\.\\. without": {"branch": None}}
        for message, changes in cases.items():
            with self.subTest(message):
                self.setUp(); self.ready()
                self.edit(**changes)
                self.refused(message, self.manager.open_pr, self.app)
                self.assertEqual(self.app.writes, [])

    def test_closed_or_elsewhere_merged_pr_is_not_reopened(self):
        for changes in ({"state": "closed"}, {"state": "closed", "merged": True, "head": {"ref": "task/one", "sha": C}}):
            with self.subTest(changes=changes):
                self.setUp(); self.ready(); self.open()
                self.app.pulls[1].update(changes)
                before = list(self.app.writes)
                self.refused("escalate instead of reopening", self.manager.open_pr, self.app)
                self.assertEqual(self.app.writes, before)

    def test_new_commit_is_pushed_to_the_open_pr(self):
        self.ready(); self.open()
        self.app.pulls[1]["head"]["sha"] = A
        self.assertEqual(self.open()["number"], 1)
        self.assertEqual([write[0] for write in self.app.writes], ["push", "open", "push"])

    def test_pr_read_back_at_another_head_is_not_recorded(self):
        self.ready()
        push = self.app.push
        self.app.push = lambda workspace, commit, branch: push(workspace, C, branch)
        self.refused("PR head differs", self.manager.open_pr, self.app)

    def test_output_commit_that_moves_during_the_read_back_is_not_recorded(self):
        self.ready()
        read = self.app.get

        def moved(path):
            if path.endswith("/pulls/1"):
                self.edit(output_commit=C)
            return read(path)
        self.app.get = moved
        with self.assertRaisesRegex(ContractError, "changed while opening"):
            self.open()
        self.assertNotIn("pull_request", self.manager.task(self.task_id))


class MergeAuthorizationTests(RefusalFixture):
    def test_change_after_the_first_checks_stops_the_next_write(self):
        """Each fact is read again inside the write transaction, whatever merging.run saw before."""
        veto = {"user": {"login": "person", "type": "User"}, "state": "CHANGES_REQUESTED", "commit_id": B}
        cases = {"A human requested changes": lambda: self.app.review_list.append(veto),
                 "target branch moved; verify again": lambda: self.app.pulls[1]["base"].update(ref="release"),
                 "Passing independent verification": lambda: self.edit(verification=None),
                 "changed before provider write": lambda: self.edit(output_commit=C)}
        for message, change in cases.items():
            with self.subTest(message):
                self.setUp(); self.start(); self.implement()
                self.app = FakeApp()
                self.manager.open_pr(self.task_id, self.token, self.app)
                self.manager.verify(self.task_id, self.token, self.verification())
                before, read, pending = list(self.app.writes), self.app.get, [change]

                def changed(path):
                    result = read(path)
                    if "/check-runs" in path and pending:
                        pending.pop()()
                    return result
                self.app.get = changed
                with self.assertRaisesRegex(ContractError, message):
                    self.manager.codex_merge(self.task_id, self.token, self.app, self.app.get)
                self.assertEqual(self.app.writes, before)


    def test_lease_that_expires_during_the_last_reads_stops_the_write(self):
        self.start(); self.implement()
        self.app = FakeApp()
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.manager.verify(self.task_id, self.token, self.verification())
        before, read, seen = list(self.app.writes), self.app.get, []
        now = [time.time()]
        lease = TurnLease(self.manager.store, lambda: now[0])
        self.manager.store.authorize = lambda db: lease.require(db, self.lease)

        def slow(path):
            seen.append(path)
            if "/reviews" in path and any("/check-runs" in earlier for earlier in seen):
                now[0] += DEFAULT_MINUTES * 60 + 1  # the reviews read inside the write transaction
            return read(path)
        self.app.get = slow
        with self.assertRaisesRegex(ContractError, "Turn lease lost"):
            self.manager.codex_merge(self.task_id, self.token, self.app, self.app.get)
        self.assertEqual(self.app.writes, before)


class ProviderReadTests(RefusalFixture):
    def ready(self):
        self.start(); self.implement()
        self.app = FakeApp()
        self.manager.open_pr(self.task_id, self.token, self.app)
        self.manager.verify(self.task_id, self.token, self.verification())

    def test_observed_head_must_be_a_full_commit(self):
        self.ready()
        for commit in ("abc", "B" * 40):
            with self.subTest(commit=commit):
                self.refused("Expected full commit", self.manager.observe_head, commit)

    def test_head_that_moved_before_the_merge_goes_back_to_verification(self):
        self.ready()
        self.app.pulls[1]["head"]["sha"] = C
        before = list(self.app.writes)
        with self.assertRaisesRegex(ContractError, "PR head moved after verification"):
            self.manager.codex_merge(self.task_id, self.token, self.app, self.app.get)
        task = self.manager.task(self.task_id)
        self.assertEqual((task["phase"], task["output_commit"], task["verification"]), ("verifying", C, None))
        self.assertEqual(self.app.writes, before)

    def test_incomplete_or_outdated_merge_receipt_is_not_recorded(self):
        self.ready()
        receipt = {"accepted_commit": B, "merged_commit": C, "reviewer": "codex-bot[bot]", "merger": "codex-bot[bot]",
                   "pr_url": self.app.pulls[1]["html_url"], "evidence": "Provider read"}
        confirm = "contract_master.manager.github.confirm"
        missing = {name: value for name, value in receipt.items() if name != "merger"}
        for bad in (missing, dict(receipt, merger=""), dict(receipt, extra="field")):
            with self.subTest(receipt=bad), mock.patch(confirm, return_value=bad):
                self.refused("receipt is incomplete", self.manager.confirm_merge, self.app.get, receipt["pr_url"])
        with mock.patch(confirm, return_value=dict(receipt, accepted_commit=C)):
            self.refused("differs from currently verified", self.manager.confirm_merge, self.app.get, receipt["pr_url"])


class CompleteTests(RefusalFixture):
    def ready(self):
        self.start(); self.implement()
        self.manager.verify(self.task_id, self.token, self.verification())

    def test_verification_is_judged_before_the_merge_receipt(self):
        self.ready()
        evidence = self.completion(confirm=False)
        self.refused("Independent provider confirmation", self.manager.complete, evidence)
        self.refused("Current verification", self.manager.complete, dict(evidence, accepted_commit=A))
        self.refused("Current verification", self.manager.complete, dict(evidence, task_id="task-other"))
        self.edit(verification=None)
        self.refused("Current verification", self.manager.complete, evidence)

    def test_every_merge_field_must_match_the_receipt(self):
        self.ready()
        evidence = self.completion()
        for field, value in {"merged_commit": A, "reviewer": "other", "merger": "other",
                             "pr_url": "https://github.com/example/repo/pull/2"}.items():
            with self.subTest(field):
                self.refused("Independent provider confirmation", self.manager.complete,
                             dict(evidence, **{field: value}))


class RecoveryTests(RefusalFixture):
    def test_release_needs_settlement_evidence_and_records_it(self):
        self.start()
        self.edit(phase="done")
        self.refused("Positive Orca settlement evidence", self.manager.release, "")
        self.manager.release(self.task_id, self.token, "Orca settled the Dispatch")
        self.assertEqual(self.manager.task(self.task_id)["release_evidence"], "Orca settled the Dispatch")

    def test_supersede_needs_settlement_evidence_and_records_it(self):
        self.start()
        self.manager.intake(dict(self.issue, goal="Another goal", updated_at="2026-10-25T01:00:00.000Z"))
        self.refused("Settlement evidence required", self.manager.supersede, "")
        self.manager.supersede(self.task_id, self.token, "Orca settled the Dispatch")
        task = self.manager.task(self.task_id)
        self.assertEqual((task["phase"], task["settlement_evidence"]), ("superseded", "Orca settled the Dispatch"))

    def test_orca_receipt_must_be_complete_and_for_the_prepared_dispatch(self):
        self.start()
        self.manager.prepare_dispatch(self.task_id, self.token, self.runner)
        receipt = {"run_id": "run", "orca_task_id": "orca-task", "dispatch_id": "dispatch", "status": "running",
                   "request_id": self.manager.task(self.task_id)["dispatch_request_id"], "recovery": "Read it back"}
        missing = {name: value for name, value in receipt.items() if name != "recovery"}
        for bad in (missing, dict(receipt, recovery=""), dict(receipt, extra="field")):
            with self.subTest(receipt=bad):
                self.refused("Incomplete Orca authority receipt", self.manager.record_orca_receipt, bad)
        self.refused("differs from prepared attempt", self.manager.record_orca_receipt,
                     dict(receipt, request_id="another-request"))
        self.manager.record_orca_receipt(self.task_id, self.token, receipt)

    def test_supersede_needs_a_changed_and_complete_issue(self):
        self.start()
        self.refused("No material revision pending", self.manager.supersede, "Orca settled the Dispatch")
        self.edit(needs_replan=True)
        self.refused("Unchanged revision", self.manager.supersede, "Orca settled the Dispatch")
        self.manager.invalidate_issue("issue-1", "Issue is incomplete")
        self.refused("Clarify incomplete issue", self.manager.supersede, "Orca settled the Dispatch")

    def test_handoff_must_describe_the_owned_task(self):
        self.start()
        good = self.handoff()
        for changes in ({"task_id": "task-other"}, {"phase": "verifying"}, {"branch": "task/other"},
                        {"workspace": str(self.root / "elsewhere")}):
            with self.subTest(changes=changes):
                self.refused("does not describe authoritative task", self.manager.handoff, dict(good, **changes))
        self.refused("HANDOFF owner mismatch", self.manager.handoff, dict(good, owner="other"))
        self.manager.handoff(self.task_id, self.token, good)


class SettlementTests(RefusalFixture):
    def test_evidence_shape_is_judged_before_the_task(self):
        self.start()  # The issue is open, so valid evidence would be refused for that instead.
        good = {"task_id": self.task_id, "pr_url": "https://github.com/example/repo/pull/1", "state": "merged",
                "actor": "person", "head_sha": B, "reason": "Merged by hand"}
        for message, evidence in (("needs exactly: actor", ["not", "a", "record"]),
                                  ("needs exactly: actor", dict(good, reason=7)),
                                  ("state merged or closed", dict(good, state="open")),
                                  ("full head commit", dict(good, head_sha="B" * 40)),
                                  ("Only a task whose issue is closed", good)):
            with self.subTest(message=message):
                self.refused(message, self.manager.settle_external, evidence, None)

    def test_pr_of_another_repository_is_refused(self):
        self.start()
        self.edit(blocked="Issue is closed")
        self.refused("PR must belong to the registered repository", self.manager.settle_external,
                     {"task_id": self.task_id, "pr_url": "https://github.com/example/other/pull/1", "state": "merged",
                      "actor": "person", "head_sha": B, "reason": "Merged by hand"}, None)


if __name__ == "__main__":
    unittest.main()
