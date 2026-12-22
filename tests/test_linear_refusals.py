"""What the adapters refuse from the Orca CLI and from Linear, and what they accept beside it."""
import json
import subprocess
import unittest
from unittest import mock

import test_adapters
from contract_master import adapters
from contract_master.adapters import LinearTransport, Orca, latest_handoff, normalize, validate_issue
from contract_master.contracts import ContractError, ProviderError
from contract_master.outbox import BeforeSendError, Outbox
from support import WorkflowFixture
from test_draft_issue_send import IDENTIFIER, FakeDraftOrca, drafted, entry, payload


class OrcaCallTests(unittest.TestCase):
    def call(self, stdout, returncode=0, **options):
        reply = subprocess.CompletedProcess(["orca"], returncode, stdout=stdout, stderr="")
        with mock.patch.object(adapters.subprocess, "run", return_value=reply) as self.run_:
            return Orca("orca-test").call("linear", "issue", "T-1", **options)

    def test_the_default_executable_is_not_the_screen_reader_called_orca(self):
        for env, given, expected in (({}, None, "orca-ide"), ({"ORCA_DEV_REPO_ROOT": "/src"}, None, "orca-dev"),
                                     ({"ORCA_DEV_REPO_ROOT": "/src", "ORCA_CLI_COMMAND": "mine"}, None, "mine"),
                                     ({"ORCA_CLI_COMMAND": "mine"}, "given", "given")):
            with self.subTest(env=env, given=given), mock.patch.dict(adapters.os.environ, env, clear=True):
                self.assertEqual(Orca(given).executable, expected)

    def test_a_reply_is_its_result(self):
        self.assertEqual(self.call('{"ok": true, "result": {"id": "1"}}', body="text"), {"id": "1"})
        self.assertEqual(self.run_.call_args.args[0], ["orca-test", "linear", "issue", "T-1", "--json"])
        self.assertEqual(self.run_.call_args.kwargs["input"], "text")
        self.assertEqual(self.call('{"id": "1"}'), {"id": "1"})

    def test_a_reply_that_is_not_json_is_refused(self):
        with self.assertRaisesRegex(ProviderError, "unreadable receipt"):
            self.call("Segmentation fault")

    def test_a_command_that_does_not_end_is_refused(self):
        with mock.patch.object(adapters.subprocess, "run", side_effect=subprocess.TimeoutExpired("orca", 45)) as run:
            with self.assertRaisesRegex(ProviderError, "did not complete: TimeoutExpired"):
                Orca("orca-test").call("status")
        self.assertEqual(run.call_args.kwargs["timeout"], 45)

    def test_a_failure_is_refused_and_keeps_its_next_steps(self):
        error = {"code": "linear_write_uncertain", "nextSteps": ["read back"]}
        for stdout, returncode in ((json.dumps({"ok": False, "error": error}), 0),
                                   (json.dumps({"ok": True, "error": error}), 1)):
            with self.subTest(returncode=returncode), self.assertRaises(ProviderError) as caught:
                self.call(stdout, returncode)
            self.assertEqual(json.loads(str(caught.exception)), error)


class Pages(Orca):
    """An Orca that lists one or two pages; it stops a listing that never ends, which would fill the memory."""

    def __init__(self, *pages):
        super().__init__("orca-test")
        self.pages, self.calls = pages, []

    def call(self, *argv, body=None):
        self.calls.append(argv)
        if len(self.calls) > 5:
            raise AssertionError("listing does not end")
        return self.pages[-1 if "--cursor" in argv else 0]  # without a cursor, always the first page


class ListingTests(unittest.TestCase):
    def test_a_listing_that_cannot_go_on_is_refused(self):
        for page in ({"issues": [], "truncated": True}, {"issues": [], "meta": {"hasMore": True}},
                     {"issues": [], "truncated": True, "nextCursor": "same"}):
            with self.subTest(page=page), self.assertRaisesRegex(ProviderError, "without progress cursor"):
                list(Pages(page).project_issues("project", "workspace"))
        # Without a cursor the third read would start again at the first page.
        with self.assertRaisesRegex(ProviderError, "without progress cursor"):
            list(Pages({"issues": [], "truncated": True, "nextCursor": "c2"},
                       {"issues": [], "truncated": True}).project_issues("project", "workspace"))

    def test_the_next_page_is_asked_with_its_cursor(self):
        for more in ({"truncated": True, "nextCursor": "c2"}, {"meta": {"hasMore": True, "nextCursor": "c2"}}):
            with self.subTest(more=more):
                orca = Pages(dict(more, issues=[{"id": "1"}]), {"issues": [{"id": "2"}]})
                self.assertEqual([issue["id"] for issue in orca.project_issues("p", "w")], ["1", "2"])
                self.assertNotIn("--cursor", orca.calls[0])
                self.assertEqual(orca.calls[1][-2:], ("--cursor", "c2"))


class IssueReadTests(unittest.TestCase):
    def test_an_issue_read_that_does_not_say_it_is_complete_is_refused(self):
        for change in ({"partial": True}, {"partial": None}, {"includeErrors": ["comments"]}, {"includeErrors": None}):
            with self.subTest(change=change):
                result = test_adapters.AdapterTests.orca_1_4_308_issue()
                result["meta"].update(change)
                with self.assertRaisesRegex(ProviderError, "Incomplete issue context"):
                    Pages(result).issue("T-1", "workspace")


    def test_a_handoff_is_searched_only_in_readable_comments(self):
        good = {"id": "c", "createdAt": "2026-12-01T00:00:00Z", "body": "HANDOFF"}
        full = {"issue": {"identifier": "T-1"}, "comments": [good]}
        self.assertEqual(latest_handoff(full)["handoff"], good)
        for bad in ("text", dict(good, body=None), dict(good, createdAt="yesterday"), dict(good, createdAt=None)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ProviderError, "Unreadable comment"):
                latest_handoff(dict(full, comments=[good, bad]))


class RunnerTests(unittest.TestCase):
    def test_only_an_enabled_live_runner_gets_a_command(self):
        task = {"allowed_scope": ["src"], "acceptance_criteria": ["Works"]}
        with mock.patch.object(adapters, "validate"):  # the runner's shape is not the point here
            for enabled, mode, accepted in ((True, "live", True), (False, "live", False), (True, "simulated", False)):
                runner = {"enabled": enabled, "mode": mode, "agent": "deepseek"}
                with self.subTest(runner=runner):
                    def command():
                        return Orca("orca-test").worker_command(task, "task", "run", runner, "request", "/work/t")
                    if accepted:
                        self.assertIn("worker-start", command()["argv"])
                    else:
                        with self.assertRaisesRegex(ContractError, "no verified live integration"):
                            command()


class IssueRuleTests(WorkflowFixture):
    full = test_adapters.AdapterTests.full
    outbox_count = test_adapters.AdapterTests.outbox_count
    reconcile_with = test_adapters.AdapterTests.reconcile_with

    def test_a_block_with_other_fields_is_refused(self):
        for old, new in (('"goal"', '"kind": "tracking", "goal"'), ('"goal"', '"aim"')):
            full = self.full()
            full["issue"]["description"] = full["issue"]["description"].replace(old, new, 1)
            with self.subTest(new=new), self.assertRaisesRegex(ContractError, "missing or unauthorized fields"):
                normalize(full)

    def test_an_issue_without_a_description_has_no_block(self):
        full = self.full()
        full["issue"]["description"] = None
        with self.assertRaisesRegex(ContractError, "Missing one complete contract-master block"):
            normalize(full)

    def test_a_blocking_relation_must_agree_on_its_direction(self):
        for direction, relationship in (("inbound", "blocks"), ("outbound", "blockedBy"), (None, "blocks"),
                                        ("inbound", None)):
            relation = {"type": "blocks", "direction": direction, "relationship": relationship,
                        "relatedIssue": {"id": "d"}}
            with self.subTest(relation=relation), self.assertRaisesRegex(ContractError, "Ambiguous directional"):
                normalize(self.full(relations=[relation]))

    def test_only_known_relations_are_accepted(self):
        for kind in ("related", "duplicate"):
            self.assertEqual(normalize(self.full(relations=[{"type": kind}]))["dependencies"], [])
        for relation in ({"type": "similar"}, {}):
            with self.subTest(relation=relation), self.assertRaisesRegex(ContractError, "Unknown dependency relation"):
                normalize(self.full(relations=[relation]))

    def test_an_issue_of_an_unregistered_project_is_not_valid(self):
        full = self.full()
        full["issue"]["project"]["id"] = "other-project"
        with self.assertRaisesRegex(ContractError, "Unregistered project/repository"):
            validate_issue(self.registry, full)

    def test_a_dependency_without_an_identifier_asks_for_triage(self):
        relation = {"type": "blocks", "direction": "inbound", "relationship": "blockedBy", "relatedIssue": {"id": "d"}}
        before = self.outbox_count()
        outcome = self.reconcile_with(self.full(relations=[relation]))[0]
        self.assertEqual((outcome["queued"], outcome["reason"]),
                         (False, "Dependency identifier missing from provider context"))
        self.assertEqual(self.outbox_count(), before + 1)
        self.reconcile_with(self.full(relations=[relation]))
        self.assertEqual(self.outbox_count(), before + 1)  # the next pass does not ask again

    def test_the_first_rule_that_skips_an_issue_names_the_reason(self):
        approval = "Awaiting approval: remove the needs-approval label"
        parent, manual = "Tracking parent; executable children own the work", "Manual/ops issue; automation skipped"
        child = [{"id": "child"}]
        for labels, children, reason in ((["needs-approval", "manual"], child, approval),
                                         (["manual"], child, parent), (["Manual"], [], manual)):
            with self.subTest(labels=labels, children=children):
                self.setUp()
                self.start()
                full = self.full(children=children)
                full["issue"]["labels"] = [{"id": name, "name": name} for name in labels]
                before = self.outbox_count()
                self.assertEqual(self.reconcile_with(full)[0], {"queued": False, "issue": "TEST-1", "reason": reason})
                task = self.manager.task(self.task_id)
                self.assertEqual((task["blocked"], task["needs_replan"]), (reason, True))
                self.assertEqual(self.outbox_count(), before)


class SendRefusalTests(WorkflowFixture):
    def test_an_unreadable_create_receipt_is_uncertain_and_never_sent_again(self):
        for receipt in (None, "created", {}, {"issue": {"id": "1"}}, {"issue": {"id": "", "identifier": "T-9"}},
                        {"issue": {"id": 1, "identifier": "T-9"}}):
            with self.subTest(receipt=receipt):
                self.setUp()
                orca = FakeDraftOrca()
                create = mock.Mock(return_value=receipt)
                orca.call = create
                outbox = Outbox(self.manager.store)
                outbox.enqueue("k", "TEST-1", payload())
                transport = LinearTransport(orca, "workspace")
                self.assertEqual([outbox.flush_one(transport), outbox.flush_one(transport)], ["uncertain"] * 2)
                with self.manager.store.transaction(write=False) as db:
                    self.assertIn("Unreadable create receipt", db.execute("SELECT receipt FROM outbox").fetchone()[0])
                create.assert_called_once()  # the issue may exist: no second create, no relation

    def test_a_listed_entry_that_is_not_an_issue_is_not_read_as_no_match(self):
        orca = mock.Mock(spec=Orca)
        orca.project_issues.return_value = ["bad"]
        with self.assertRaisesRegex(ProviderError, "Unreadable description"):
            LinearTransport(orca, "workspace").lookup(entry())

    def test_a_draft_is_delivered_only_when_related_to_the_issue_it_follows(self):
        right = {"type": "related", "relatedIssue": {"identifier": "TEST-1"}}
        for relations, delivered in (([right], True), ([dict(right, type="duplicate")], False), (None, False),
                                     ([dict(right, relatedIssue={"identifier": "TEST-2"})], False),
                                     ([dict(right, relatedIssue=None)], False)):
            with self.subTest(relations=relations):
                orca = mock.Mock(spec=Orca)
                fake = FakeDraftOrca()
                issue = drafted(fake, IDENTIFIER, entry())
                orca.project_issues.return_value = [issue]
                orca.issue.return_value = {"issue": issue, "relations": relations}
                self.assertEqual(LinearTransport(orca, "workspace").lookup(entry()) is not None, delivered)

    def test_draft_labels_that_are_not_a_list_are_refused(self):
        orca = mock.Mock(spec=Orca)
        value = entry(payload=json.dumps(payload(labels="needs-approval")))
        with self.assertRaisesRegex(ContractError, "must carry needs-approval"):
            LinearTransport(orca, "workspace").send(value)
        self.assertEqual(orca.mock_calls, [])

    def test_a_failed_read_is_offline_unless_the_draft_itself_is_at_fault(self):
        comment = {"key": "k", "issue": "TEST-1", "payload": json.dumps({"kind": "comment", "body": "text"})}
        for value, fault, raised in ((comment, ContractError("bad"), BeforeSendError),
                                     (comment, KeyError("issue"), BeforeSendError),
                                     (entry(), KeyError("issue"), BeforeSendError),
                                     (entry(), ProviderError("down"), BeforeSendError),
                                     (entry(), ContractError("bad"), ContractError)):
            with self.subTest(kind=json.loads(value["payload"])["kind"], fault=fault):
                orca = mock.Mock(spec=Orca)
                orca.issue.side_effect = orca.project_issues.side_effect = fault
                with self.assertRaises(raised):
                    LinearTransport(orca, "workspace").send(value)
                orca.call.assert_not_called()

    def test_a_status_never_reopens_a_closed_issue(self):
        status = {"key": "k", "issue": "TEST-1", "payload": json.dumps({"kind": "status", "state": "In Review"})}
        for closed in ("completed", "canceled", "duplicate"):
            with self.subTest(closed=closed):
                orca = mock.Mock(spec=Orca)
                orca.issue.return_value = {"issue": {"state": {"name": "Closed", "type": closed}}, "comments": []}
                with self.assertRaisesRegex(ContractError, "Closed issue state"):
                    LinearTransport(orca, "workspace").send(status)
                orca.call.assert_not_called()

    def test_an_unknown_operation_is_refused_without_a_write(self):
        orca = mock.Mock(spec=Orca)
        orca.issue.return_value = {"issue": {"state": {"name": "Todo", "type": "unstarted"}}, "comments": []}
        unknown = {"key": "k", "issue": "TEST-1", "payload": json.dumps({"kind": "archive"})}
        with self.assertRaisesRegex(ContractError, "Unsupported outbox operation"):
            LinearTransport(orca, "workspace").send(unknown)
        orca.call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
