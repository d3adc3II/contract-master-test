"""D3S-229: a completed follow-up closes the escalated issue and its pull request."""
import argparse
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contract_master import __main__ as cli
from contract_master import brief as brief_module
from contract_master import evidence
from contract_master.contracts import ContractError, ROOT
from contract_master.outbox import BeforeSendError
from contract_master.store import Store

import test_followup_draft as followup_tests
from support import B, C, FakeApp, FakeReader

PR_URL = "https://github.com/example/repo/pull/8"
ESCALATED_URL = "https://github.com/example/repo/pull/7"


class CloseApp:
    """In-memory GitHub for close_escalated_pr; records every call and write."""
    def __init__(self, head, state="open", merged=False, comments=()):
        self.pull_record = {"number": 7, "state": state, "merged": merged, "head": {"sha": head}}
        self.comments = [{"body": body} for body in comments]
        self.calls, self.writes = [], []

    def pull(self, number):
        self.calls.append(("pull", number))
        return dict(self.pull_record)

    def issue_comments(self, number):
        self.calls.append(("issue_comments", number))
        return list(self.comments)

    def comment(self, number, body):
        self.calls.append(("comment", number))
        self.writes.append(("comment", number, body))
        self.comments.append({"body": body})

    def close_pull(self, number):
        self.calls.append(("close_pull", number))
        self.writes.append(("close", number))
        self.pull_record["state"] = "closed"


class RacingApp(CloseApp):
    """GitHub where something changes the PR after the manager's first read."""
    def __init__(self, head, change, **kwargs):
        super().__init__(head, **kwargs)
        self.change = change

    def issue_comments(self, number):
        comments = super().issue_comments(number)
        self.pull_record.update(self.change)
        return comments


class FollowupCloseFixture(followup_tests.FollowupFixture):
    """An escalated task at a real commit, its delivered follow-up issue, and a follow-up task."""

    def setUp(self):
        super().setUp()
        self.work, self.base, self.esc, self.head, self.merged = self.make_repository()
        self.escalate()
        self.escalated_at(self.esc)
        self.draft_result = self.manager.draft_followup(self.task_id, self.token, self.draft())
        self.block = self.draft_result["block"]
        self.deliver()

    # A real repository: base <- escalated <- verified head, and a squash merge off base only.
    def git_in(self, repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE).decode()

    def make_commit(self, repo, message, files):
        for name, text in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git_in(repo, "add", "-A")
        self.git_in(repo, "commit", "-qm", message)
        return self.git_in(repo, "rev-parse", "HEAD").strip()

    def make_repository(self):
        repo = self.root / "work"
        repo.mkdir()
        self.git_in(repo, "init", "-q")
        self.git_in(repo, "config", "user.email", "fixture@example.invalid")
        self.git_in(repo, "config", "user.name", "Fixture")
        base = self.make_commit(repo, "base", {"src/parser.py": "base\n"})
        escalated = self.make_commit(repo, "escalated", {"src/parser.py": "escalated\n"})
        head = self.make_commit(repo, "verified head", {"tests/test_parser.py": "check\n"})
        self.git_in(repo, "checkout", "-q", base)
        merged = self.make_commit(repo, "squash merge off base", {"src/parser.py": "merged\n"})
        return repo, base, escalated, head, merged

    def escalated_at(self, commit):
        with self.manager.store.transaction() as db:
            task = Store.task(db, self.task_id)
            task["output_commit"] = commit
            task["pull_request"] = {"number": 7, "url": ESCALATED_URL, "opened_by": "coordinator",
                                    "commit": commit}
            Store.save(db, task)

    def deliver(self, issue_id="issue-2", status="delivered"):
        receipt = json.dumps({"issue_id": issue_id, "identifier": "TEST-2", "related": True})
        with self.manager.store.transaction() as db:
            db.execute("UPDATE outbox SET status=?,receipt=? WHERE key=?",
                       (status, receipt if status == "delivered" else None, self.task_id + ":followup:draft"))

    def followup_issue(self, base, criteria):
        return dict(self.issue, issue_id="issue-2", identifier="TEST-2", base_commit=base,
                    goal="Reject empty and whitespace-only tokens", acceptance_criteria=list(criteria),
                    allowed_scope=["src/parser.py"])

    def start_followup(self, base=None, criteria=None):
        issue = self.followup_issue(self.esc if base is None else base,
                                    self.block["acceptance_criteria"] if criteria is None else criteria)
        self.followup_id = self.manager.intake(issue)["task_id"]
        self.followup_token = self.manager.claim(self.followup_id, "coordinator",
                                                 self.root / "followup-workspace", "task/two")
        self.manager.pin_context(self.followup_id, self.followup_token, self.reference)
        self.manager.record_plan(self.followup_id, self.followup_token,
                                 dict(self.plan, task_id=self.followup_id))
        return issue

    def run_followup(self, head, merged):
        task = self.manager.prepare_dispatch(self.followup_id, self.followup_token, self.runner)
        result = {"version": "1.0", "task_id": self.followup_id, "attempt": task["attempt"],
                  "plan_revision": 1, "context_digest": self.reference["digest"], "output_commit": head,
                  "change_summary": "Empty and whitespace tokens rejected",
                  "tests": self.checks(head), "unresolved_concerns": [], "artifacts": ["test log fixture"],
                  "changed_files": ["src/parser.py"]}
        self.manager.implementation(self.followup_id, self.followup_token, result)
        criteria = self.manager.task(self.followup_id)["issue"]["acceptance_criteria"]
        verification = {"version": "1.0", "task_id": self.followup_id, "author": "codex",
                        "reviewed_commit": head, "plan_revision": 1,
                        "context_digest": self.reference["digest"], "verdict": "pass",
                        "acceptance_evidence": [{"criterion": criterion, "passed": True,
                                                 "evidence": "Independent evidence for " + criterion}
                                                for criterion in criteria],
                        "checks": self.checks(head), "corrections": [],
                        "diff_evidence": "git diff base..output reviewed independently"}
        self.manager.verify(self.followup_id, self.followup_token, verification)
        provider = MergedProvider(merged)
        self.manager.confirm_merge(self.followup_id, self.followup_token, provider, PR_URL)
        return PR_URL

    def completion_evidence(self, accepted, merged, pr_url):
        return {"version": "1.0", "task_id": self.followup_id, "author": "claude",
                "accepted_commit": accepted, "merged_commit": merged, "pr_url": pr_url,
                "reviewer": "codex-bot[bot]", "merger": "codex-bot[bot]",
                "provider_evidence": "Fake provider: Codex approval and merge on exact head",
                "correspondence_evidence": "Squash merge carries the accepted change",
                "acceptance_evidence": ["Acceptance reconfirmed on the merged commit"],
                "checks": self.checks(merged)}

    def complete_followup(self, accepted, merged, pr_url, ancestry):
        return self.manager.complete(self.followup_id, self.followup_token,
                                     self.completion_evidence(accepted, merged, pr_url), ancestry=ancestry)

    def ancestry(self, commit):
        return evidence.descends(self.work, self.esc, commit)

    def close_ready(self):
        self.start_followup()
        url = self.run_followup(self.head, self.merged)
        result = self.complete_followup(self.head, self.merged, url, self.ancestry(self.head))
        self.assertEqual(result, {"followup_closure": {"closed": True}})
        return url

    def pending(self):
        return brief_module.turn_brief(self.manager.store, {"linear_workspace": "ws"}, None,
                                       self.root / "no-spool")["pending_closures"]

    def escalated_rows(self):
        with self.manager.store.transaction(write=False) as db:
            return [dict(row) for row in db.execute(
                "SELECT key,issue,payload,status FROM outbox WHERE issue=? ORDER BY sequence",
                (self.issue["identifier"],))]

    def followup_rows(self):
        with self.manager.store.transaction(write=False) as db:
            return [dict(row) for row in db.execute("SELECT * FROM followups ORDER BY issue")]


class MergedProvider:
    def __init__(self, merged):
        self.merged = merged

    def confirm(self, repo, url, commit, identity):
        return {"accepted_commit": commit, "merged_commit": self.merged, "reviewer": "codex-bot[bot]",
                "merger": "codex-bot[bot]", "pr_url": url, "evidence": "Fake provider merge receipt"}


class LinkingTests(FollowupCloseFixture):
    def test_new_task_for_the_delivered_followup_issue_is_linked(self):
        issue = self.manager.intake(self.followup_issue(self.esc, self.block["acceptance_criteria"]))
        self.assertTrue(issue["queued"])
        task = self.manager.task(issue["task_id"])
        self.assertEqual(task["followup_of"], {"task": self.task_id, "issue": self.issue["issue_id"]})
        self.assertEqual(self.followup_rows()[0]["followup_issue"], "issue-2")

    def test_an_ordinary_issue_gets_no_followup_link(self):
        ordinary = dict(self.issue, issue_id="issue-3", identifier="TEST-3")
        task = self.manager.task(self.manager.intake(ordinary)["task_id"])
        self.assertNotIn("followup_of", task)
        self.assertIsNone(self.followup_rows()[0]["followup_issue"])

    def test_a_pending_draft_links_nothing(self):
        self.deliver(status="pending")
        task = self.manager.task(self.manager.intake(
            self.followup_issue(self.esc, self.block["acceptance_criteria"]))["task_id"])
        self.assertNotIn("followup_of", task)
        self.assertIsNone(self.followup_rows()[0]["followup_issue"])

    def test_a_delayed_ack_links_the_existing_followup_task(self):
        self.deliver(status="sending")
        issue = self.followup_issue(self.esc, self.block["acceptance_criteria"])
        created = self.manager.intake(issue)
        self.assertTrue(created["queued"])
        self.assertNotIn("followup_of", self.manager.task(created["task_id"]))
        self.assertIsNone(self.followup_rows()[0]["followup_issue"])

        self.deliver()
        again = self.manager.intake(issue)

        self.assertEqual(again["task_id"], created["task_id"])
        self.assertEqual(self.manager.task(created["task_id"])["followup_of"],
                         {"task": self.task_id, "issue": self.issue["issue_id"]})
        self.assertEqual(self.followup_rows()[0]["followup_issue"], "issue-2")


class RevisionTests(FollowupCloseFixture):
    def test_a_revision_keeps_the_link_and_the_replacement_closes_the_issue(self):
        issue = self.start_followup()
        self.run_followup(self.head, self.merged)
        self.assertEqual(self.manager.task(self.followup_id)["followup_of"],
                         {"task": self.task_id, "issue": self.issue["issue_id"]})

        revised = dict(issue, goal="Reject empty and whitespace-only tokens in the lexer",
                       updated_at="2026-12-13T00:00:00.000Z")
        self.assertEqual(self.manager.intake(revised)["task_id"], self.followup_id)
        self.assertTrue(self.manager.task(self.followup_id)["needs_replan"])

        outcomes = self.manager.supersede(self.followup_id, self.followup_token,
                                          "Orca positively settled the old Dispatch")
        replacement = next(outcome["task_id"] for outcome in outcomes if outcome.get("queued"))

        token = self.manager.claim(replacement, "coordinator", self.root / "replacement", "task/two")
        self.manager.pin_context(replacement, token, self.reference)
        self.manager.record_plan(replacement, token, dict(self.plan, task_id=replacement))
        self.followup_id, self.followup_token = replacement, token
        self.assertEqual(self.manager.task(replacement)["followup_of"],
                         {"task": self.task_id, "issue": self.issue["issue_id"]})

        url = self.run_followup(self.head, self.merged)
        result = self.complete_followup(self.head, self.merged, url, self.ancestry(self.head))

        self.assertEqual(result, {"followup_closure": {"closed": True}})
        keys = {row["key"] for row in self.escalated_rows()}
        self.assertIn(self.task_id + ":followup:" + replacement + ":completion", keys)
        self.assertIn(self.task_id + ":followup:" + replacement + ":done", keys)

    def test_a_second_completion_after_a_reopen_gets_its_own_updates(self):
        self.close_ready()
        first = self.followup_id
        revised = dict(self.followup_issue(self.esc, self.block["acceptance_criteria"]),
                       goal="Reject empty and whitespace-only tokens in the lexer",
                       updated_at="2026-12-14T00:00:00.000Z")
        outcome = self.manager.intake(revised)
        self.assertTrue(outcome["queued"])
        second = outcome["task_id"]
        self.assertNotEqual(second, first)
        self.assertEqual(self.manager.task(second)["followup_of"],
                         {"task": self.task_id, "issue": self.issue["issue_id"]})
        token = self.manager.claim(second, "coordinator", self.root / "second", "task/three")
        self.manager.pin_context(second, token, self.reference)
        self.manager.record_plan(second, token, dict(self.plan, task_id=second))
        self.followup_id, self.followup_token = second, token

        url = self.run_followup(self.head, self.merged)
        result = self.complete_followup(self.head, self.merged, url, self.ancestry(self.head))

        self.assertEqual(result, {"followup_closure": {"closed": True}})
        rows = {row["key"]: row for row in self.escalated_rows()}
        for task in (first, second):
            for suffix in (":completion", ":done"):
                self.assertIn(self.task_id + ":followup:" + task + suffix, rows)
        self.assertEqual(rows[self.task_id + ":followup:" + second + ":done"]["status"], "pending")
        self.assertEqual(self.manager.task(self.task_id)["followup_completion"]["followup_task"], second)


class HandOffKeptTests(FollowupCloseFixture):
    def test_a_later_completion_keeps_the_hand_off_to_a_person(self):
        self.close_ready()
        first, first_token = self.followup_id, self.followup_token
        moved = self.manager.close_escalated_pr(first, first_token, CloseApp(self.head))
        self.manager.release(first, first_token, "Orca positively settled the Dispatch")
        revised = dict(self.followup_issue(self.esc, self.block["acceptance_criteria"]),
                       goal="Reject empty and whitespace-only tokens in the lexer",
                       updated_at="2026-12-14T00:00:00.000Z")
        second = self.manager.intake(revised)["task_id"]
        token = self.manager.claim(second, "coordinator", self.root / "second", "task/three")
        self.manager.pin_context(second, token, self.reference)
        self.manager.record_plan(second, token, dict(self.plan, task_id=second))
        self.followup_id, self.followup_token = second, token
        url = self.run_followup(self.head, self.merged)
        self.assertEqual(self.complete_followup(self.head, self.merged, url, self.ancestry(self.head)),
                         {"followup_closure": {"closed": True}})

        completion = self.manager.task(self.task_id)["followup_completion"]
        self.assertEqual(completion["followup_task"], second)
        self.assertEqual(completion["left_to_person"], {"reason": moved["reason"], "head": self.head})
        app = CloseApp(self.esc)  # even with the head back at the escalated output commit
        self.assertEqual(self.manager.close_escalated_pr(second, token, app), moved)
        self.assertEqual(app.calls, [])


class ClosureTests(FollowupCloseFixture):
    def test_all_four_hold_with_a_squash_merge(self):
        self.start_followup()
        url = self.run_followup(self.head, self.merged)
        self.assertFalse(self.ancestry(self.merged)["descends"])
        before = self.escalated_rows()

        result = self.complete_followup(self.head, self.merged, url, self.ancestry(self.head))

        self.assertEqual(result, {"followup_closure": {"closed": True}})
        new = [row for row in self.escalated_rows() if row["key"] not in {r["key"] for r in before}]
        self.assertEqual({row["key"] for row in new},
                         {self.task_id + ":followup:" + self.followup_id + ":completion",
                          self.task_id + ":followup:" + self.followup_id + ":done"})
        payloads = [json.loads(row["payload"]) for row in new]
        self.assertTrue(any(p["kind"] == "comment" and p["body"].startswith("FOLLOW-UP COMPLETED\n")
                            for p in payloads))
        self.assertTrue(any(p["kind"] == "status" and p["state"] == "Done" for p in payloads))
        record = json.loads([p["body"] for p in payloads if p["kind"] == "comment"][0].split("\n", 1)[1])

        escalated = self.manager.task(self.task_id)
        self.assertEqual(escalated["phase"], "escalated")
        self.assertEqual(escalated["followup_completion"],
                         dict(record, pr_closed=False))
        self.assertEqual(record, {"followup_task": self.followup_id, "followup_issue": "TEST-2",
                                  "accepted_commit": self.head, "merged_commit": self.merged,
                                  "pr_url": url})
        followup = self.manager.task(self.followup_id)
        self.assertEqual(followup["phase"], "done")
        self.assertEqual(followup["followup_closure"], {"closed": True})

    def assert_refused(self, reason, base=None, ancestry="read", criteria=None):
        self.start_followup(base=base, criteria=criteria)
        url = self.run_followup(self.head, self.merged)
        before, escalated = self.escalated_rows(), self.manager.task(self.task_id)
        given = None if ancestry is None else self.ancestry(self.head)
        result = self.complete_followup(self.head, self.merged, url, given)
        self.assertEqual(result, {"followup_closure": {"closed": False, "reason": reason}})
        self.assertEqual(self.escalated_rows(), before)
        self.assertEqual(self.manager.task(self.task_id), escalated)
        self.assertEqual(self.manager.task(self.followup_id)["phase"], "done")
        return result

    def test_a_different_base_leaves_the_escalated_issue_alone(self):
        self.assert_refused("Follow-up base is not the escalated output commit", base=self.base)

    def test_a_head_that_does_not_descend_leaves_the_escalated_issue_alone(self):
        self.start_followup()
        url = self.run_followup(self.merged, self.merged)
        before, escalated = self.escalated_rows(), self.manager.task(self.task_id)
        result = self.complete_followup(self.merged, self.merged, url, self.ancestry(self.merged))
        self.assertEqual(result, {"followup_closure": {
            "closed": False, "reason": "Verified head does not descend from the escalated output commit"}})
        self.assertEqual(self.escalated_rows(), before)
        self.assertEqual(self.manager.task(self.task_id), escalated)
        self.assertEqual(self.manager.task(self.followup_id)["phase"], "done")

    def test_a_missing_ancestry_read_is_refused_before_completion_and_can_be_retried(self):
        self.start_followup()
        url = self.run_followup(self.head, self.merged)
        before = self.escalated_rows()
        with self.assertRaises(ContractError) as caught:
            self.complete_followup(self.head, self.merged, url, None)
        self.assertIn("run complete with --workspace", str(caught.exception))
        self.assertEqual(self.manager.task(self.followup_id)["phase"], "awaiting_review")
        self.assertEqual(self.escalated_rows(), before)

        result = self.complete_followup(self.head, self.merged, url, self.ancestry(self.head))
        self.assertEqual(result, {"followup_closure": {"closed": True}})
        self.assertEqual(self.manager.task(self.followup_id)["phase"], "done")

    def test_a_missing_carry_over_criterion_leaves_the_escalated_issue_alone(self):
        self.assert_refused("Carry-over criterion missing from the passing verification",
                            criteria=self.block["acceptance_criteria"][:-1])

    def test_a_missing_followup_draft_leaves_the_escalated_issue_alone(self):
        with self.manager.store.transaction() as db:
            escalated = Store.task(db, self.task_id)
            del escalated["followup_draft"]
            Store.save(db, escalated)
        self.assert_refused("Carry-over criterion missing from the passing verification")

    def test_a_task_that_is_no_longer_escalated_leaves_it_alone(self):
        with self.manager.store.transaction() as db:
            escalated = Store.task(db, self.task_id)
            escalated["phase"] = "superseded"
            Store.save(db, escalated)
        self.assert_refused("Escalated task is no longer escalated")

    def test_a_repository_mismatch_leaves_the_escalated_issue_alone(self):
        self.start_followup()
        url = self.run_followup(self.head, self.merged)
        with self.manager.store.transaction() as db:
            task = Store.task(db, self.followup_id)
            task["issue"]["repo_id"] = "other/repo"
            Store.save(db, task)
        before, escalated = self.escalated_rows(), self.manager.task(self.task_id)

        result = self.complete_followup(self.head, self.merged, url, self.ancestry(self.head))

        self.assertEqual(result, {"followup_closure": {
            "closed": False, "reason": "Follow-up repository differs from the escalated repository"}})
        self.assertEqual(self.escalated_rows(), before)
        self.assertEqual(self.manager.task(self.task_id), escalated)
        self.assertEqual(self.manager.task(self.followup_id)["phase"], "done")


class CloseEscalatedPrTests(FollowupCloseFixture):
    def marker(self):
        return "<!-- contract-master:" + self.task_id + ":followup-close -->"

    def test_open_pull_request_gets_one_comment_then_closes(self):
        self.close_ready()
        app = CloseApp(self.esc)
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, app),
                         {"closed": True, "number": 7})
        self.assertEqual([write[0] for write in app.writes], ["comment", "close"])
        body = app.writes[0][2]
        self.assertIn("Superseded by follow-up TEST-2, merged in " + PR_URL, body)
        self.assertIn("(" + self.merged + ")", body)
        self.assertIn(self.marker(), body)
        self.assertEqual(app.pull_record["state"], "closed")
        self.assertTrue(self.manager.task(self.task_id)["followup_completion"]["pr_closed"])

        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, app),
                         {"closed": True, "already": True})
        self.assertEqual(len(app.writes), 2)

    def test_a_closed_pull_request_with_the_marker_writes_nothing(self):
        self.close_ready()
        app = CloseApp(self.esc, state="closed", comments=["earlier note", self.marker()])
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, app),
                         {"closed": True, "number": 7})
        self.assertEqual(app.writes, [])
        self.assertTrue(self.manager.task(self.task_id)["followup_completion"]["pr_closed"])

    def test_a_merged_pull_request_is_recorded_without_writes_and_clears_the_pending_closure(self):
        self.close_ready()
        app = CloseApp(self.esc, state="closed", merged=True)
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, app),
                         {"closed": False, "merged": True, "number": 7})
        self.assertEqual(app.writes, [])
        self.assertEqual(app.calls, [("pull", 7)])
        completion = self.manager.task(self.task_id)["followup_completion"]
        self.assertTrue(completion["pr_closed"])
        self.assertTrue(completion["pr_merged"])
        brief = brief_module.turn_brief(self.manager.store, {"linear_workspace": "ws"}, None,
                                        self.root / "no-spool")
        self.assertEqual(brief["pending_closures"], [])
        self.manager.release(self.followup_id, self.followup_token, "Orca positively settled the Dispatch")

    def test_a_moved_head_writes_nothing_and_leaves_the_pr_to_a_person(self):
        self.close_ready()
        app = CloseApp(self.head)
        refused = {"closed": False, "reason": "Escalated PR head moved after escalation; a person decides",
                   "number": 7, "head": self.head}
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, app), refused)
        self.assertEqual(app.writes, [])
        self.assertEqual(app.calls, [("pull", 7)])
        completion = self.manager.task(self.task_id)["followup_completion"]
        self.assertFalse(completion["pr_closed"])
        self.assertEqual(completion["left_to_person"], {"reason": refused["reason"], "head": self.head})
        self.assertEqual(self.pending()[0]["left_to_person"], refused["reason"])

        # A rerun repeats the refusal without asking GitHub again, even if the head came back.
        later = CloseApp(self.esc)
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, later), refused)
        self.assertEqual(later.calls, [])
        self.manager.release(self.followup_id, self.followup_token, "Orca positively settled the Dispatch")
        self.assertEqual(self.pending(), [])

    def assert_left_to_person(self, app, reason, head):
        result = self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertEqual(result, {"closed": False, "reason": reason, "number": 7, "head": head})
        self.assertEqual(app.calls[-1], ("pull", 7))
        completion = self.manager.task(self.task_id)["followup_completion"]
        self.assertFalse(completion["pr_closed"])
        self.assertEqual(completion["left_to_person"], {"reason": reason, "head": head})
        self.assertEqual(self.pending()[0]["left_to_person"], reason)

    def test_a_push_before_the_close_is_read_back_and_left_to_a_person(self):
        self.close_ready()
        app = RacingApp(self.esc, {"head": {"sha": self.head}})
        self.assert_left_to_person(app, "Escalated PR head moved before the close; a person decides", self.head)
        self.assertEqual([write[0] for write in app.writes], ["comment", "close"])

    def test_a_reopen_before_the_record_is_read_back_and_left_to_a_person(self):
        self.close_ready()
        app = RacingApp(self.esc, {"state": "open"}, state="closed", comments=[self.marker()])
        self.assert_left_to_person(app, "Escalated PR is open again after the close; a person decides", self.esc)
        self.assertEqual(app.writes, [])

    def test_a_reopen_after_an_interrupted_close_is_not_closed_again(self):
        self.close_ready()
        app = CloseApp(self.esc)

        def interrupted(number):
            app.writes.append(("close", number))
            app.pull_record["state"] = "closed"
            raise RuntimeError("connection reset after GitHub accepted the close")

        app.close_pull = interrupted
        with self.assertRaises(RuntimeError):
            self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertTrue(self.manager.task(self.task_id)["followup_completion"]["close_attempted"])
        app.pull_record["state"] = "open"  # a person reopens it before the retry
        reason = "Escalated PR is open after an attempted close; a person decides"
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, app),
                         {"closed": False, "reason": reason, "number": 7, "head": self.esc})
        self.assertEqual([write[0] for write in app.writes], ["comment", "close"])

    def test_an_attempted_close_that_landed_is_confirmed_on_retry(self):
        self.close_ready()
        app = CloseApp(self.esc)

        def interrupted(number):
            app.writes.append(("close", number))
            app.pull_record["state"] = "closed"
            raise RuntimeError("connection reset after GitHub accepted the close")

        app.close_pull = interrupted
        with self.assertRaises(RuntimeError):
            self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.followup_token, app),
                         {"closed": True, "number": 7})
        self.assertEqual([write[0] for write in app.writes], ["comment", "close"])

    def test_an_unreadable_head_is_refused_without_writes(self):
        self.close_ready()
        app = CloseApp(None)
        with self.assertRaises(ContractError) as caught:
            self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertIn("Escalated PR head is unreadable", str(caught.exception))
        self.assertEqual(app.writes, [])
        completion = self.manager.task(self.task_id)["followup_completion"]
        self.assertFalse(completion["pr_closed"])
        self.assertNotIn("left_to_person", completion)

    def test_an_unclosed_followup_is_refused_before_any_provider_call(self):
        self.start_followup()
        url = self.run_followup(self.head, self.merged)
        self.complete_followup(self.head, self.merged, url, self.ancestry(self.merged))
        app = CloseApp(self.esc)
        with self.assertRaises(ContractError) as caught:
            self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertIn("Follow-up closure did not complete", str(caught.exception))
        self.assertEqual(app.calls, [])

    def test_a_lost_lease_writes_nothing(self):
        self.close_ready()
        app = CloseApp(self.esc)
        leased = []

        def authorize(db):
            leased.append(True)
            if len(leased) > 1:
                raise BeforeSendError("turn lease lost before provider mutation")

        self.manager.store.authorize = authorize
        with self.assertRaises(BeforeSendError):
            self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertEqual(app.writes, [])
        self.assertFalse(self.manager.task(self.task_id)["followup_completion"]["pr_closed"])

    def test_settle_external_is_refused_for_an_escalated_task(self):
        app = FakeApp()
        with self.assertRaises(ContractError) as caught:
            self.manager.settle_external(self.task_id, self.token, {
                "task_id": self.task_id, "pr_url": ESCALATED_URL, "state": "merged",
                "actor": "person", "head_sha": self.esc, "reason": "Merged by hand"}, FakeReader(app))
        self.assertIn("Invalid phase: escalated", str(caught.exception))
        self.assertEqual(app.writes, [])

    def test_a_repository_mismatch_is_refused_without_any_provider_call(self):
        self.close_ready()
        with self.manager.store.transaction() as db:
            task = Store.task(db, self.followup_id)
            task["issue"]["repo_id"] = "other/repo"
            Store.save(db, task)
        app = CloseApp(self.esc)
        with self.assertRaises(ContractError) as caught:
            self.manager.close_escalated_pr(self.followup_id, self.followup_token, app)
        self.assertIn("Follow-up repository differs from the escalated repository", str(caught.exception))
        self.assertEqual(app.calls, [])
        self.assertFalse(self.manager.task(self.task_id)["followup_completion"]["pr_closed"])


class PendingClosureTests(FollowupCloseFixture):
    def brief(self):
        return brief_module.turn_brief(self.manager.store, {"linear_workspace": "ws"}, None,
                                       self.root / "no-spool")

    def test_the_brief_lists_the_closure_until_the_pr_is_closed(self):
        self.close_ready()
        self.assertEqual(self.brief()["pending_closures"],
                         [{"escalated_task": self.task_id, "issue": self.issue["identifier"],
                           "followup_task": self.followup_id, "pr": ESCALATED_URL}])

        self.manager.close_escalated_pr(self.followup_id, self.followup_token, CloseApp(self.esc))

        self.assertEqual(self.brief()["pending_closures"], [])


class ClosureTokenRecoveryTests(FollowupCloseFixture):
    """A later turn recovers the done follow-up's token while its closure is pending, and only then."""

    def reclaim(self, owner="coordinator", workspace="followup-workspace"):
        return self.manager.claim(self.followup_id, owner, self.root / workspace, "task/two")

    def test_the_same_owner_recovers_the_token_while_the_closure_is_pending(self):
        self.close_ready()
        self.assertEqual(self.reclaim(), self.followup_token)
        self.assertEqual(self.manager.close_escalated_pr(self.followup_id, self.reclaim(), CloseApp(self.esc)),
                         {"closed": True, "number": 7})

    def test_another_owner_or_workspace_is_refused(self):
        self.close_ready()
        for owner, workspace in (("someone-else", "followup-workspace"), ("coordinator", "other-workspace")):
            with self.assertRaises(ContractError) as caught:
                self.reclaim(owner, workspace)
            self.assertIn("Task is settled", str(caught.exception))

    def test_a_finished_closure_ends_the_recovery(self):
        self.close_ready()
        self.manager.close_escalated_pr(self.followup_id, self.followup_token, CloseApp(self.esc))
        with self.assertRaises(ContractError) as caught:
            self.reclaim()
        self.assertIn("Task is settled", str(caught.exception))

    def test_a_hand_off_keeps_the_recovery_until_release(self):
        self.close_ready()
        self.manager.close_escalated_pr(self.followup_id, self.followup_token, CloseApp(self.head))
        self.assertEqual(self.reclaim(), self.followup_token)
        self.manager.release(self.followup_id, self.reclaim(), "Orca positively settled the Dispatch")
        with self.assertRaises(ContractError) as caught:
            self.reclaim()
        self.assertIn("Task is settled", str(caught.exception))

    def test_a_done_followup_without_a_closure_stays_settled(self):
        self.start_followup()
        url = self.run_followup(self.head, self.merged)
        self.complete_followup(self.head, self.merged, url, self.ancestry(self.merged))
        with self.assertRaises(ContractError) as caught:
            self.reclaim()
        self.assertIn("Task is settled", str(caught.exception))


class AncestryTests(FollowupCloseFixture):
    def test_descends_reads_real_ancestry(self):
        self.assertEqual(self.ancestry(self.head),
                         {"ancestor": self.esc, "commit": self.head, "descends": True})
        self.assertEqual(self.ancestry(self.merged),
                         {"ancestor": self.esc, "commit": self.merged, "descends": False})

    def test_descends_refuses_an_unreadable_workspace(self):
        with self.assertRaises(ContractError) as caught:
            evidence.descends(self.root / "missing", self.esc, self.head)
        self.assertIn("Cannot read ancestry in", str(caught.exception))

    def test_descends_refuses_a_commit_that_is_not_full_lowercase_hex(self):
        for bad in (self.esc.upper(), self.esc[:39], "HEAD", "--upload-pack=evil", None):
            with self.subTest(value=bad):
                with self.assertRaises(ContractError) as caught:
                    evidence.descends(self.work, bad, self.head)
                self.assertIn("must be a full 40-character commit ID", str(caught.exception))

    def test_descends_reads_objects_without_replacement_refs(self):
        run = mock.Mock(returncode=0)
        with mock.patch.object(evidence.subprocess, "run", return_value=run) as called:
            self.assertEqual(evidence.descends(self.work, self.esc, self.head),
                             {"ancestor": self.esc, "commit": self.head, "descends": True})
        argv = called.call_args[0][0]
        self.assertIn("--no-replace-objects", argv)


class ClosureCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.registry = self.root / "registry.json"
        repo = {"url": "https://github.com/example/repo", "merge_gate_audited": False,
                "linear_projects": ["project-1"], "allowed_scope": ["src"], "checks": {}}
        self.registry.write_text(json.dumps({"automation_enabled": False,
                                             "repositories": {"example/repo": repo}}))
        self.report = self.root / "completion.json"
        self.report.write_text(json.dumps({"accepted_commit": B, "merged_commit": C}))

    def parse(self, *extra, command="complete"):
        positionals = {"complete": ["T", "TOKEN", str(self.report)],
                       "close-escalated-pr": ["T", "TOKEN"]}[command]
        return cli.parser().parse_args(["--registry", str(self.registry), "--database",
                                        str(self.root / "db.sqlite3"), command, *positionals,
                                        "--lease", "L", *extra])

    def test_the_command_is_a_leased_live_github_write(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            cli.parser().parse_args(["close-escalated-pr", "T", "TOKEN"])
        self.assertFalse(self.parse(command="close-escalated-pr").live)
        self.assertTrue(self.parse("--live", command="close-escalated-pr").live)
        self.assertIn("- `close-escalated-pr TASK TOKEN [--live]`", cli.syntax_sheet())

    def test_without_live_it_is_a_dry_run_listing_the_steps(self):
        task = {"id": "T", "phase": "done", "branch": "task/two", "output_commit": None,
                "issue": {"repo_id": "example/repo", "identifier": "TEST-2"},
                "followup_closure": {"closed": True}, "followup_of": {"task": "E"}}
        with mock.patch.object(cli, "Manager") as manager:
            manager.return_value.task.return_value = task
            result = cli.run(self.parse(command="close-escalated-pr"))
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["steps"], ["read escalated PR", "comment with follow-up link once",
                                           "close PR if open"])
        manager.return_value.close_escalated_pr.assert_not_called()

    def test_live_is_refused_before_a_client_exists_while_the_gates_are_closed(self):
        task = {"id": "T", "phase": "done", "branch": "task/two", "output_commit": None,
                "issue": {"repo_id": "example/repo", "identifier": "TEST-2"},
                "followup_closure": {"closed": True}, "followup_of": {"task": "E"}}
        with mock.patch.object(cli, "Manager") as manager, \
                mock.patch.object(cli.github_app, "RepoApp") as client:
            manager.return_value.task.return_value = task
            with self.assertRaises(ContractError) as caught:
                cli.run(self.parse("--live", command="close-escalated-pr"))
        self.assertIn("Live GitHub writes are not enabled", str(caught.exception))
        client.assert_not_called()
        manager.return_value.close_escalated_pr.assert_not_called()

    def test_a_task_without_a_followup_link_is_refused(self):
        task = {"id": "T", "phase": "done", "branch": "task/two", "output_commit": None,
                "issue": {"repo_id": "example/repo", "identifier": "TEST-2"},
                "followup_closure": {"closed": True}}
        with mock.patch.object(cli, "Manager") as manager:
            manager.return_value.task.return_value = task
            with self.assertRaises(ContractError) as caught:
                cli.run(self.parse(command="close-escalated-pr"))
        self.assertIn("Task is not a linked follow-up", str(caught.exception))

    def run_complete(self, tasks, *extra):
        calls = []
        fake = mock.MagicMock()
        fake.task.side_effect = lambda task_id: tasks[task_id]
        fake.complete.side_effect = lambda *a, **k: calls.append(k) or "ok"
        with mock.patch.object(cli, "Manager", return_value=fake), \
                mock.patch.object(cli.evidence, "tree_match",
                                  return_value={"accepted_tree": B, "merged_tree": C}) as trees, \
                mock.patch.object(cli.evidence, "descends",
                                  return_value={"ancestor": B, "commit": B, "descends": True}) as descends:
            cli.run(self.parse(*extra))
        return calls[0], trees, descends

    def test_complete_passes_ancestry_for_a_linked_task_with_a_workspace(self):
        tasks = {"T": {"id": "T", "output_commit": B, "followup_of": {"task": "E", "issue": "i"}},
                 "E": {"output_commit": B}}
        kwargs, trees, descends = self.run_complete(tasks, "--workspace", str(self.root))
        descends.assert_called_once_with(str(self.root), B, B)
        trees.assert_called_once_with(str(self.root), B, C)
        self.assertEqual(kwargs["ancestry"], {"ancestor": B, "commit": B, "descends": True})

    def test_complete_passes_no_ancestry_for_an_ordinary_task(self):
        tasks = {"T": {"id": "T", "output_commit": B}}
        kwargs, _, descends = self.run_complete(tasks, "--workspace", str(self.root))
        descends.assert_not_called()
        self.assertIsNone(kwargs["ancestry"])

    def test_complete_passes_no_ancestry_without_a_workspace(self):
        tasks = {"T": {"id": "T", "output_commit": B, "followup_of": {"task": "E", "issue": "i"}},
                 "E": {"output_commit": B}}
        kwargs, trees, descends = self.run_complete(tasks)
        trees.assert_not_called()
        descends.assert_not_called()
        self.assertIsNone(kwargs["ancestry"])


class CloseClientRepositoryTests(FollowupCloseFixture):
    """The live client acts for the escalated repository, and a mismatch writes nothing."""

    def setUp(self):
        super().setUp()
        audited = {"merge_gate_audited": True, "github_apps": {
            "pr": {"slug": "orca", "app_id": 1, "installation_id": 11, "key_reference": "op://v/pr/key"},
            "merge": {"slug": "codex-bot", "app_id": 2, "installation_id": 22,
                      "key_reference": "op://v/merge/key"}}}
        self.registry["repositories"]["example/repo"].update(audited)
        other = copy.deepcopy(self.registry["repositories"]["example/repo"])
        other.update(url="https://github.com/other/repo")
        other.pop("linear_label", None)
        self.registry["repositories"]["other/repo"] = other
        self.registry["automation_enabled"] = True

    def test_the_client_is_built_for_the_escalated_repository(self):
        self.close_ready()
        # The follow-up task now belongs to another registered repository than the escalated one.
        with self.manager.store.transaction() as db:
            task = Store.task(db, self.followup_id)
            task["issue"]["repo_id"] = "other/repo"
            Store.save(db, task)
        built, app = [], CloseApp(self.esc)

        def factory(policy, role):
            built.append((policy, role))
            return app

        args = argparse.Namespace(command="close-escalated-pr", task=self.followup_id,
                                   token=self.followup_token, live=True)
        with mock.patch.object(cli.github_app, "RepoApp", side_effect=factory):
            with self.assertRaises(ContractError) as caught:
                cli.close_escalated_pr(self.manager, self.registry, args)

        self.assertIn("Follow-up repository differs from the escalated repository", str(caught.exception))
        self.assertEqual([(policy["url"], role) for policy, role in built],
                         [("https://github.com/example/repo", "pr")])
        self.assertEqual(app.writes, [])


class FollowupCloseDocsTests(unittest.TestCase):
    def read(self, path):
        return (ROOT / path).read_text()

    def test_workflow_states_the_escalated_followup_route(self):
        gates = " ".join(self.read("docs/policies/workflow.md").split())
        self.assertIn("An escalated task stays `escalated`; its follow-up issue", gates)
        self.assertIn("`complete` also enqueues a completion comment and Done for the escalated issue", gates)
        self.assertIn("`close-escalated-pr` closes the escalated PR", gates)
        self.assertIn("carry-over criterion", gates)

    def test_coordinator_phases_run_close_escalated_pr_before_release(self):
        merge = " ".join(self.read("docs/operations/coordinator-phases.md").split())
        self.assertIn("`close-escalated-pr TASK TOKEN --live` before `release`", merge)
        self.assertIn("followup_closure.closed: true", merge)
        self.assertIn("if `closed: false`, record the reason with `handoff`", merge)

    def test_coordinator_phases_treat_a_pending_closure_as_next_turn_work(self):
        merge = " ".join(self.read("docs/operations/coordinator-phases.md").split())
        self.assertIn("A brief that lists `pending_closures` means `close-escalated-pr` did not finish", merge)
        self.assertIn("do not `release` the follow-up task before it succeeds", merge)

    def test_cm_completion_names_the_followup_closure_and_never_by_hand(self):
        skill = " ".join(self.read(".claude/skills/cm-completion/SKILL.md").split())
        self.assertIn("`close-escalated-pr TASK TOKEN --live`", skill)
        self.assertIn("carry-over criterion", skill)
        self.assertIn("Never close the escalated issue or PR by hand", skill)


if __name__ == "__main__":
    unittest.main()
