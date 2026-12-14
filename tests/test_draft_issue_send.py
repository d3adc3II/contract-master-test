import json
import unittest

from contract_master.adapters import LinearTransport
from contract_master.contracts import ContractError, ProviderError, ROOT, digest
from contract_master.outbox import (BeforeSendError, Outbox, RefusedBeforeWrite, SendNotAttempted,
                                    error_receipt)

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


def drafted(orca, identifier, value):
    """Add the issue exactly as `send` creates it: payload title, body and visible key line."""
    data = json.loads(value["payload"])
    description = (data["body"].rstrip() + "\n\nContract Master outbox key: " + digest(value["key"])
                   + "\n\n" + LinearTransport.marker(value))
    return orca.add_issue(identifier, description, project=data["project"], title=data["title"])


class FakeDraftOrca:
    """In-memory Linear: `create` appends an issue, `relation add` appends a relation."""
    def __init__(self):
        self.calls = []
        self.issues = {}
        self.relations = {}
        self.fail = {}

    def add_issue(self, identifier, description, project="project-1", title=""):
        issue = {"id": "issue-" + str(len(self.issues) + 1), "identifier": identifier,
                 "project": project, "description": description, "title": title}
        self.issues[identifier] = issue
        self.relations[identifier] = []
        return issue

    def project_issues(self, project, workspace):
        return [{"id": issue["id"], "identifier": identifier, "description": issue["description"],
                 "title": issue["title"]}
                for identifier, issue in self.issues.items() if issue["project"] == project]

    def issue(self, identifier, workspace):
        issue = self.issues[identifier]
        return {"issue": {"id": issue["id"], "identifier": identifier, "description": issue["description"],
                          "title": issue["title"]},
                "comments": [], "relations": list(self.relations[identifier])}

    def call(self, *argv, body=None):
        self.calls.append((argv, body))
        if argv[:2] == ("linear", "create"):
            if "create" in self.fail:
                raise self.fail.pop("create")
            identifier = "TEST-" + str(100 + len(self.issues))
            issue = self.add_issue(identifier, body or "", option(argv, "--project"),
                                   title=option(argv, "--title"))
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
    def duplicate_draft(self, drafted_survivor=False):
        orca = FakeDraftOrca()
        value = entry()
        description = "duplicate\n\n" + digest(value["key"])
        if drafted_survivor:
            drafted(orca, "TEST-100", value)
        else:
            orca.add_issue("TEST-100", description)
        orca.add_issue("TEST-101", description)
        outbox = Outbox(self.manager.store)
        outbox.enqueue(value["key"], value["issue"], payload())
        return orca, outbox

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

    def test_lease_lost_after_create_keeps_entry_sending_and_recovery_only_adds_relation(self):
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
                raise ContractError("turn lease lost")

        self.manager.store.authorize = authorize
        outbox = Outbox(self.manager.store)
        outbox.enqueue("task-1:followup:draft", "TEST-1", payload())

        with self.assertRaises(SendNotAttempted) as caught:
            outbox.flush_one(LinearTransport(orca, "ws"))
        recovery = caught.exception.recovery
        self.assertEqual(self.status(), "sending")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(orca.relations_calls(), [])
        self.assertEqual(json.loads(self.receipt()), {"send_id": recovery["send_id"]})

        with self.assertRaises(ContractError):
            outbox.recover_not_sent(recovery)
        self.assertEqual(self.status(), "sending")

        armed["lost"] = False
        self.assertEqual(outbox.recover_not_sent(recovery), "pending")
        self.assertEqual(self.status(), "pending")
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(len(orca.relations_calls()), 1)
        self.assertEqual(orca.relations_calls()[0][0][3], IDENTIFIER)

    def test_duplicate_refusal_keeps_send_id_and_writes_nothing(self):
        orca, outbox = self.duplicate_draft()

        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        self.assertEqual(self.status(), "sending")
        saved = json.loads(self.receipt())
        self.assertEqual(set(saved), {"send_id", "error", "type"})
        self.assertEqual(saved["type"], "RefusedBeforeWrite")
        self.assertTrue(saved["send_id"])
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

    def test_duplicate_refusal_still_refused_while_both_issues_exist(self):
        orca, outbox = self.duplicate_draft()
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        before = self.receipt()

        with self.assertRaises(RefusedBeforeWrite):
            outbox.flush_one(LinearTransport(orca, "ws"))
        self.assertEqual(self.status(), "sending")
        self.assertEqual(self.receipt(), before)
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

    def test_duplicate_refusal_recovers_once_no_issue_carries_the_key(self):
        orca, outbox = self.duplicate_draft()
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        before = self.receipt()
        saved = json.loads(before)
        orca.issues.clear()
        orca.relations.clear()

        with self.assertRaises(SendNotAttempted) as caught:
            outbox.flush_one(LinearTransport(orca, "ws"))
        recovery = caught.exception.recovery
        self.assertEqual(recovery["send_id"], saved["send_id"])
        self.assertEqual(self.status(), "sending")
        self.assertEqual(self.receipt(), before)
        self.assertEqual(outbox.recover_not_sent(recovery), "pending")
        self.assertEqual(self.status(), "pending")
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(len(orca.relations_calls()), 1)

    def test_duplicate_refusal_delivers_the_one_remaining_related_issue_without_create(self):
        orca, outbox = self.duplicate_draft(drafted_survivor=True)
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        del orca.issues["TEST-101"]
        del orca.relations["TEST-101"]
        orca.relations["TEST-100"].append(
            {"type": "related", "relatedIssue": {"identifier": "TEST-1"}})

        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

    def test_duplicate_refusal_with_one_unrelated_survivor_stays_uncertain_without_writes(self):
        orca, outbox = self.duplicate_draft(drafted_survivor=True)
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        before = self.receipt()
        del orca.issues["TEST-101"]
        del orca.relations["TEST-101"]

        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(self.receipt(), before)
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

        orca.relations["TEST-100"].append(
            {"type": "related", "relatedIssue": {"identifier": "TEST-1"}})
        self.assertEqual(outbox.flush_one(LinearTransport(orca, "ws")), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

    def test_refusal_receipt_without_absent_method_stays_uncertain(self):
        class LookupOnlyTransport:
            def lookup(self, entry):
                return None

        outbox = Outbox(self.manager.store)
        value = entry()
        outbox.enqueue(value["key"], value["issue"], payload())
        refusal = json.dumps({"send_id": "abc", "error": "duplicate", "type": "RefusedBeforeWrite"})
        with self.manager.store.transaction() as db:
            db.execute("UPDATE outbox SET status='sending',receipt=? WHERE key=?", (refusal, value["key"]))

        self.assertEqual(outbox.flush_one(LookupOnlyTransport()), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(self.receipt(), refusal)

    def test_absent_is_read_only_and_false_for_other_kinds(self):
        orca = FakeDraftOrca()
        transport = LinearTransport(orca, "ws")
        value = entry()

        self.assertFalse(transport.absent(entry(payload=json.dumps({"kind": "comment", "body": "x"}))))
        self.assertTrue(transport.absent(value))

        orca.add_issue(IDENTIFIER, "issue\n\n" + digest(value["key"]))
        self.assertFalse(transport.absent(value))
        self.assertEqual(orca.calls, [])

    def test_recover_not_sent_refuses_ordinary_error_and_foreign_refusal_receipts(self):
        outbox = Outbox(self.manager.store)
        outbox.enqueue("task-1:followup:draft", "TEST-1", payload())
        outbox.enqueue("task-1:followup:other", "TEST-1", payload())
        with self.manager.store.transaction() as db:
            ordinary, foreign = db.execute("SELECT sequence,key FROM outbox ORDER BY sequence").fetchall()
            db.execute("UPDATE outbox SET status='sending',receipt=? WHERE sequence=?",
                       (error_receipt(ContractError("x")), ordinary["sequence"]))
            db.execute("UPDATE outbox SET status='sending',receipt=? WHERE sequence=?",
                       (json.dumps({"send_id": "other", "error": "refused", "type": "RefusedBeforeWrite"}),
                        foreign["sequence"]))

        with self.assertRaises(ContractError):
            outbox.recover_not_sent({"key": ordinary["key"], "sequence": ordinary["sequence"], "send_id": "abc"})
        with self.assertRaises(ContractError):
            outbox.recover_not_sent({"key": foreign["key"], "sequence": foreign["sequence"], "send_id": "abc"})
        with self.manager.store.transaction(write=False) as db:
            statuses = [row[0] for row in db.execute("SELECT status FROM outbox ORDER BY sequence").fetchall()]
        self.assertEqual(statuses, ["sending", "sending"])

    def test_ordinary_uncertain_draft_with_no_issue_stays_uncertain(self):
        outbox = Outbox(self.manager.store)
        value = entry()
        outbox.enqueue(value["key"], value["issue"], payload())
        with self.manager.store.transaction() as db:
            db.execute("UPDATE outbox SET status='sending',receipt=? WHERE key=?",
                       (json.dumps({"send_id": "abc"}), value["key"]))

        self.assertEqual(outbox.flush_one(LinearTransport(FakeDraftOrca(), "ws")), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(json.loads(self.receipt()), {"send_id": "abc"})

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

    def test_lone_drafted_issue_without_relation_is_adopted_with_only_the_relation(self):
        orca = FakeDraftOrca()
        value = entry()
        drafted(orca, IDENTIFIER, value)
        outbox = Outbox(self.manager.store)
        outbox.enqueue(value["key"], value["issue"], payload())
        transport = LinearTransport(orca, "ws")

        self.assertEqual(outbox.flush_one(transport), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(orca.creates(), [])
        self.assertEqual(len(orca.relations_calls()), 1)
        self.assertEqual(orca.relations_calls()[0][0][3], IDENTIFIER)

    def test_lone_match_with_other_title_is_refused_without_writes(self):
        orca = FakeDraftOrca()
        value = entry()
        issue = drafted(orca, IDENTIFIER, value)
        issue["title"] = "Something else"
        outbox = Outbox(self.manager.store)
        outbox.enqueue(value["key"], value["issue"], payload())
        transport = LinearTransport(orca, "ws")

        self.assertEqual(outbox.flush_one(transport), "uncertain")
        self.assertEqual(self.status(), "sending")
        saved_text = self.receipt()
        saved = json.loads(saved_text)
        self.assertEqual(set(saved), {"send_id", "error", "type"})
        self.assertEqual(saved["type"], "RefusedBeforeWrite")
        self.assertIn(IDENTIFIER, saved["error"])
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

        self.assertEqual(outbox.flush_one(transport), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(self.receipt(), saved_text)
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

    def test_lone_match_with_bare_digest_is_refused_without_writes(self):
        orca = FakeDraftOrca()
        value = entry()
        orca.add_issue(IDENTIFIER, digest(value["key"]), title=payload()["title"])
        outbox = Outbox(self.manager.store)
        outbox.enqueue(value["key"], value["issue"], payload())
        transport = LinearTransport(orca, "ws")

        self.assertEqual(outbox.flush_one(transport), "uncertain")
        self.assertEqual(self.status(), "sending")
        saved_text = self.receipt()
        saved = json.loads(saved_text)
        self.assertEqual(set(saved), {"send_id", "error", "type"})
        self.assertEqual(saved["type"], "RefusedBeforeWrite")
        self.assertIn(IDENTIFIER, saved["error"])
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

        self.assertEqual(outbox.flush_one(transport), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(self.receipt(), saved_text)
        self.assertEqual(orca.creates(), [])
        self.assertEqual(orca.relations_calls(), [])

    def test_padded_key_line_is_refused_without_writes(self):
        for prefix, suffix in ((" ", ""), ("", "  ")):
            with self.subTest(prefix=prefix, suffix=suffix):
                orca = FakeDraftOrca()
                value = entry()
                data = payload()
                description = (data["body"].rstrip() + "\n\n" + prefix + "Contract Master outbox key: "
                               + digest(value["key"]) + suffix + "\n\n" + LinearTransport.marker(value))
                orca.add_issue(IDENTIFIER, description, project=data["project"], title=data["title"])
                with self.manager.store.transaction() as db:
                    db.execute("DELETE FROM outbox")
                outbox = Outbox(self.manager.store)
                outbox.enqueue(value["key"], value["issue"], data)
                transport = LinearTransport(orca, "ws")

                self.assertEqual(outbox.flush_one(transport), "uncertain")
                self.assertEqual(self.status(), "sending")
                saved = json.loads(self.receipt())
                self.assertEqual(saved["type"], "RefusedBeforeWrite")
                self.assertIn(IDENTIFIER, saved["error"])
                self.assertEqual(orca.creates(), [])
                self.assertEqual(orca.relations_calls(), [])

    def test_related_match_with_other_title_is_not_delivered(self):
        orca = FakeDraftOrca()
        value = entry()
        issue = drafted(orca, IDENTIFIER, value)
        issue["title"] = "Something else"
        orca.relations[IDENTIFIER].append(
            {"type": "related", "relatedIssue": {"identifier": "TEST-1"}})
        transport = LinearTransport(orca, "ws")
        self.interrupted(value["key"], value["issue"], payload())

        self.assertIsNone(transport.lookup(value))
        self.assertEqual(Outbox(self.manager.store).flush_one(transport), "uncertain")
        self.assertEqual(self.status(), "sending")
        self.assertEqual(orca.calls, [])

    def test_related_match_with_padded_key_line_is_not_delivered(self):
        for prefix, suffix in ((" ", ""), ("", "  ")):
            with self.subTest(prefix=prefix, suffix=suffix):
                orca = FakeDraftOrca()
                value = entry()
                data = payload()
                description = (data["body"].rstrip() + "\n\n" + prefix + "Contract Master outbox key: "
                               + digest(value["key"]) + suffix + "\n\n" + LinearTransport.marker(value))
                orca.add_issue(IDENTIFIER, description, project=data["project"], title=data["title"])
                orca.relations[IDENTIFIER].append(
                    {"type": "related", "relatedIssue": {"identifier": "TEST-1"}})
                with self.manager.store.transaction() as db:
                    db.execute("DELETE FROM outbox")
                transport = LinearTransport(orca, "ws")
                self.interrupted(value["key"], value["issue"], data)

                self.assertIsNone(transport.lookup(value))
                self.assertEqual(orca.calls, [])

    def test_refused_mismatch_recovers_after_the_issue_is_deleted(self):
        orca = FakeDraftOrca()
        value = entry()
        issue = drafted(orca, IDENTIFIER, value)
        issue["title"] = "Something else"
        outbox = Outbox(self.manager.store)
        outbox.enqueue(value["key"], value["issue"], payload())
        transport = LinearTransport(orca, "ws")

        self.assertEqual(outbox.flush_one(transport), "uncertain")
        del orca.issues[IDENTIFIER]
        del orca.relations[IDENTIFIER]
        with self.assertRaises(SendNotAttempted) as caught:
            outbox.flush_one(transport)
        self.assertEqual(outbox.recover_not_sent(caught.exception.recovery), "pending")
        self.assertEqual(outbox.flush_one(transport), "delivered")
        self.assertEqual(self.status(), "delivered")
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(len(orca.relations_calls()), 1)

    def test_unreadable_listing_description_is_offline_without_writes(self):
        for shape in ("missing", 42):
            orca = FakeDraftOrca()
            summary = {"id": "issue-1", "identifier": IDENTIFIER}
            if shape != "missing":
                summary["description"] = shape
            orca.project_issues = lambda project, workspace, summary=summary: [summary]
            value = entry()
            with self.manager.store.transaction() as db:
                db.execute("DELETE FROM outbox")
            outbox = Outbox(self.manager.store)
            outbox.enqueue(value["key"], value["issue"], payload())
            transport = LinearTransport(orca, "ws")

            with self.subTest(shape=shape):
                self.assertEqual(outbox.flush_one(transport), "offline")
                self.assertEqual(self.status(), "pending")
                self.assertEqual(orca.calls, [])
                with self.assertRaises(ProviderError):
                    transport.absent(value)
                with self.assertRaises(ProviderError):
                    transport.lookup(value)

    def test_unreadable_full_issue_description_is_offline_without_writes(self):
        for shape in ("missing", 42):
            with self.subTest(shape=shape):
                orca = FakeDraftOrca()
                value = entry()
                issue = drafted(orca, IDENTIFIER, value)
                full_issue = {"id": issue["id"], "identifier": IDENTIFIER, "title": issue["title"]}
                if shape != "missing":
                    full_issue["description"] = shape
                orca.issue = lambda identifier, workspace, full_issue=full_issue: {
                    "issue": full_issue, "comments": [], "relations": []}
                with self.manager.store.transaction() as db:
                    db.execute("DELETE FROM outbox")
                outbox = Outbox(self.manager.store)
                outbox.enqueue(value["key"], value["issue"], payload())
                transport = LinearTransport(orca, "ws")

                self.assertEqual(outbox.flush_one(transport), "offline")
                self.assertEqual(self.status(), "pending")
                self.assertEqual(orca.calls, [])
                with self.assertRaises(ProviderError):
                    transport.lookup(value)

    def test_empty_or_null_description_is_a_non_match(self):
        orca = FakeDraftOrca()
        orca.add_issue("TEST-100", "")
        orca.add_issue("TEST-101", None)
        transport = LinearTransport(orca, "ws")
        value = entry()

        receipt = transport.send(value)

        self.assertTrue(receipt["related"])
        self.assertEqual(len(orca.creates()), 1)
        self.assertEqual(len(orca.relations_calls()), 1)

    def test_refusal_entry_with_unreadable_listing_issues_no_not_sent_receipt(self):
        orca = FakeDraftOrca()
        orca.project_issues = lambda project, workspace: [
            {"id": "issue-1", "identifier": IDENTIFIER}]
        value = entry()
        outbox = Outbox(self.manager.store)
        outbox.enqueue(value["key"], value["issue"], payload())
        refusal = json.dumps({"send_id": "abc", "error": "duplicate", "type": "RefusedBeforeWrite"})
        with self.manager.store.transaction() as db:
            db.execute("UPDATE outbox SET status='sending',receipt=? WHERE key=?", (refusal, value["key"]))
        transport = LinearTransport(orca, "ws")

        with self.assertRaises(ProviderError):
            outbox.flush_one(transport)
        self.assertEqual(self.status(), "sending")
        self.assertEqual(self.receipt(), refusal)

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

        with self.assertRaises(RefusedBeforeWrite) as caught:
            LinearTransport(orca, "ws").send(value)

        self.assertIsInstance(caught.exception, ContractError)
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
                       "`RefusedBeforeWrite`", "adds only the relation", "adds the `related` relation by hand",
                       "title equals"):
            self.assertIn(phrase, text)

    def test_coordinator_phases_allow_draft_followup(self):
        phases = (ROOT / "docs/operations/coordinator-phases.md").read_text()
        self.assertNotIn("Until the outbox can send `draft_issue`", phases)
        self.assertIn("draft-followup TASK TOKEN --file FILE", phases)


if __name__ == "__main__":
    unittest.main()
