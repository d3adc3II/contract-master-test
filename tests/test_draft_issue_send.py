import json
import unittest

from contract_master.adapters import LinearTransport
from contract_master.contracts import ContractError, ProviderError, ROOT, digest
from contract_master.outbox import BeforeSendError, Outbox

from support import WorkflowFixture

IDENTIFIER = "TEST-100"


def payload(**overrides):
    """A complete draft_issue payload with exactly the seven manager-built keys."""
    value = {"kind": "draft_issue", "title": "Fix empty-token rejection",
             "body": "Only the empty-token correction remains.\n\n"
                     "```contract-master\n{\"goal\": \"Reject empty tokens\"}\n```\n",
             "team": "TEST", "project": "project-1",
             "labels": ["needs-approval", "repo:example"], "related": "TEST-1"}
    value.update(overrides)
    return value


def entry(**overrides):
    value = {"key": "task-1:followup:draft", "issue": "TEST-1", "payload": json.dumps(payload())}
    value.update(overrides)
    return value


def option(argv, name):
    return argv[argv.index(name) + 1]


class FakeDraftOrca:
    """In-memory Linear: `create` appends an issue, `relation add` appends a relation."""
    def __init__(self):
        self.calls = []
        self.issues = {}
        self.relations = {}
        self.fail = {}

    def add_issue(self, identifier, description, project="project-1"):
        issue = {"id": "issue-" + str(len(self.issues) + 1), "identifier": identifier,
                 "project": project, "description": description}
        self.issues[identifier] = issue
        self.relations[identifier] = []
        return issue

    def project_issues(self, project, workspace):
        return [{"id": issue["id"], "identifier": identifier, "description": issue["description"]}
                for identifier, issue in self.issues.items() if issue["project"] == project]

    def issue(self, identifier, workspace):
        issue = self.issues[identifier]
        return {"issue": {"id": issue["id"], "identifier": identifier, "description": issue["description"]},
                "comments": [], "relations": list(self.relations[identifier])}

    def call(self, *argv, body=None):
        self.calls.append((argv, body))
        if argv[:2] == ("linear", "create"):
            if "create" in self.fail:
                raise self.fail.pop("create")
            identifier = "TEST-" + str(100 + len(self.issues))
            issue = self.add_issue(identifier, body or "", option(argv, "--project"))
            return {"issue": {"id": issue["id"], "identifier": identifier}}
        if argv[:3] == ("linear", "relation", "add"):
            if "relation" in self.fail:
                raise self.fail.pop("relation")
            self.relations[argv[3]].append({"type": "related", "relatedIssue": {"identifier": option(argv, "--related")}})
            return {"ok": True}
        raise AssertionError("unexpected orca call " + repr(argv))

    def creates(self):
        return [call for call in self.calls if call[0][:2] == ("linear", "create")]

    def relations_calls(self):
        return [call for call in self.calls if call[0][:3] == ("linear", "relation", "add")]


class CrashAfterSend(LinearTransport):
    """First accepted send crashes before the outbox can record the ack."""
    def __init__(self, orca, workspace):
        super().__init__(orca, workspace)
        self.crash = True

    def send(self, entry, authorize=None):
        receipt = super().send(entry, authorize=authorize)
        if self.crash:
            self.crash = False
            raise TimeoutError("process died before the ack")
        return receipt


class OutboxFixture(WorkflowFixture):
    def status(self):
        with self.manager.store.transaction(write=False) as db:
            return db.execute("SELECT status FROM outbox ORDER BY sequence").fetchone()[0]

    def receipt(self):
        with self.manager.store.transaction(write=False) as db:
            return db.execute("SELECT receipt FROM outbox ORDER BY sequence").fetchone()[0]

    def interrupted(self, key, issue, value):
        outbox = Outbox(self.manager.store)
        outbox.enqueue(key, issue, value)
        with self.manager.store.transaction() as db:
            db.execute("UPDATE outbox SET status='sending' WHERE key=?", (key,))


class DraftIssueSendTests(OutboxFixture):
    def test_send_creates_one_labelled_issue_then_relates_it(self):
        orca = FakeDraftOrca()
        transport = LinearTransport(orca, "ws")
        value = entry()

        receipt = transport.send(value)

        self.assertEqual(receipt, {"issue_id": "issue-1", "identifier": IDENTIFIER, "related": True})
        self.assertEqual(len(orca.creates()), 1)
        argv, body = orca.creates()[0]
        self.assertEqual(argv, ("linear", "create", "--title", "Fix empty-token rejection",
                                "--team", "TEST", "--project", "project-1",
                                "--label", "needs-approval", "--label", "repo:example",
                                "--workspace", "ws", "--body-file", "-"))
        self.assertIn("Contract Master outbox key: " + digest(value["key"]), body)
        self.assertTrue(body.endswith(transport.marker(value)))
        self.assertEqual(len(orca.relations_calls()), 1)
        self.assertEqual(orca.relations_calls()[0][0],
                         ("linear", "relation", "add", IDENTIFIER, "--related", "TEST-1",
                          "--type", "related", "--workspace", "ws"))

    def test_interrupted_ack_reconciles_by_marker_without_creating_twice(self):
        orca = FakeDraftOrca()
        outbox = Outbox(self.manager.store)
        outbox.enqueue("task-1:followup:draft", "TEST-1", payload())

        self.assertEqual(outbox.flush_one(CrashAfterSend(orca, "ws")), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(len(orca.creates()), 1)

        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(len(orca.creates()), 1)

    def test_ambiguous_relation_write_stays_uncertain_with_receipt(self):
        orca = FakeDraftOrca()
        orca.fail["relation"] = ProviderError(json.dumps({
            "code": "linear_write_unconfirmed",
            "data": {"writeId": "w-1", "nextSteps": ["orca linear issue X --json"]}}))
        outbox = Outbox(self.manager.store)
        outbox.enqueue("task-1:followup:draft", "TEST-1", payload())

        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        self.assertEqual(self.status(), "sending")
        receipt = self.receipt()
        self.assertIn("linear_write_unconfirmed", receipt or "")
        self.assertIn("w-1", receipt or "")
        self.assertEqual(len(orca.creates()), 1)

        # Still absent: the next flush stays uncertain and writes nothing.
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(len(orca.relations_calls()), 1)

        # Relation now visible: the next flush delivers through lookup with no write.
        orca.relations[IDENTIFIER].append(
            {"type": "related", "relatedIssue": {"identifier": "TEST-1"}})
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(len(orca.relations_calls()), 1)

    def test_lease_lost_before_relation_returns_to_pending_and_retry_only_adds_it(self):
        orca = FakeDraftOrca()
        armed = {"lost": False}
        original_call = orca.call

        def call(*argv, body=None):
            result = original_call(*argv, body=body)
            if argv[:2] == ("linear", "create"):
                armed["lost"] = True
            return result

        orca.call = call

        def authorize(db):
            if armed["lost"]:
                armed["lost"] = False
                raise BeforeSendError("turn lease lost before provider mutation")

        self.manager.store.authorize = authorize
        outbox = Outbox(self.manager.store)
        outbox.enqueue("task-1:followup:draft", "TEST-1", payload())

        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "offline")
        self.assertEqual(self.status(), "pending")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(orca.relations_calls(), [])

        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(len(orca.relations_calls()), 1)
        self.assertEqual(orca.relations_calls()[0][0][3], IDENTIFIER)

    def test_existing_issue_without_relation_stays_uncertain_and_is_read_only(self):
        orca = FakeDraftOrca()
        value = entry()
        orca.add_issue(IDENTIFIER, "issue\n\n" + digest(value["key"]))
        transport = LinearTransport(orca, "ws")
        self.interrupted(value["key"], value["issue"], payload())

        self.assertIsNone(transport.lookup(value))
        self.assertEqual(orca.calls, [])
        self.assertEqual(Outbox(self.manager.store).flush_one(transport), "uncertain")
        self.assertEqual(self.status(), "sending")

    def test_payload_without_needs_approval_is_refused_before_any_call(self):
        orca = FakeDraftOrca()
        value = entry(payload=json.dumps(payload(labels=["repo:example"])))

        with self.assertRaises(ContractError) as caught:
            LinearTransport(orca, "ws").send(value)

        self.assertIn("must carry needs-approval", str(caught.exception))
        self.assertEqual(orca.calls, [])

    def test_payload_with_unauthorized_keys_is_refused_before_any_call(self):
        orca = FakeDraftOrca()
        value = entry(payload=json.dumps(payload(extra="field")))

        with self.assertRaises(ContractError):
            LinearTransport(orca, "ws").send(value)

        self.assertEqual(orca.calls, [])

    def test_two_issues_with_the_same_key_digest_are_refused_without_writes(self):
        orca = FakeDraftOrca()
        value = entry()
        description = "duplicate\n\n" + digest(value["key"])
        orca.add_issue("TEST-100", description)
        orca.add_issue("TEST-101", description)

        with self.assertRaises(ContractError) as caught:
            LinearTransport(orca, "ws").send(value)

        self.assertIn("More than one follow-up issue", str(caught.exception))
        self.assertEqual(orca.calls, [])

    def test_authorize_runs_before_each_write_and_can_stop_before_create(self):
        orca = FakeDraftOrca()
        events = []
        LinearTransport(orca, "ws").send(entry(), authorize=lambda: events.append("authorize"))
        self.assertEqual(events, ["authorize", "authorize"])

        def refuse():
            raise BeforeSendError("turn lease lost")

        denied = FakeDraftOrca()
        with self.assertRaises(BeforeSendError):
            LinearTransport(denied, "ws").send(entry(), authorize=refuse)
        self.assertEqual(denied.calls, [])


class DraftIssueDocsTests(unittest.TestCase):
    def test_orca_md_describes_the_draft_issue_kind(self):
        text = " ".join((ROOT / "docs/operations/orca.md").read_text().split())
        for phrase in ("`draft_issue`", "`draft-followup`", "visible", "outbox key digest",
                       "adds only the relation", "adds the `related` relation by hand"):
            self.assertIn(phrase, text)

    def test_coordinator_phases_allow_draft_followup(self):
        phases = (ROOT / "docs/operations/coordinator-phases.md").read_text()
        self.assertNotIn("Until the outbox can send `draft_issue`", phases)
        self.assertIn("draft-followup TASK TOKEN --file FILE", phases)


if __name__ == "__main__":
    unittest.main()
