import copy
import json
from contract_master.adapters import Intake, LinearTransport, Orca, normalize, provider_status, validate_issue
from contract_master.contracts import ContractError, ProviderError
from contract_master import github
from contract_master.outbox import BeforeSendError, Outbox
from support import FakeLinear, WorkflowFixture, A, B, C


REPO = "https://github.com/example/repo"
CODEX = {"login": "codex-bot[bot]", "type": "Bot"}


def codex_review(state, commit=B):
    return {"user": dict(CODEX), "state": state, "commit_id": commit}


def human_review(state, commit=B):
    return {"user": {"login": "person", "type": "User"}, "state": state, "commit_id": commit}


class CodexProvider:
    """Fake GitHub reads; defaults describe a Codex approval and merge of head B."""
    def __init__(self):
        self.head, self.merged, self.merger, self.reviews = B, True, dict(CODEX), [codex_review("APPROVED")]

    def get(self, path):
        if "/reviews?" in path:
            return self.reviews
        return {"number": 1, "state": "closed", "merged": self.merged, "head": {"sha": self.head},
                "base": {"ref": "main"}, "merged_by": self.merger, "merge_commit_sha": C}

    def confirm(self, repo, url, commit, identity):
        return github.confirm(github.RepoReads(repo, self.get), url, commit, identity)


class AdapterTests(WorkflowFixture):
    def full(self, **updates):
        block = {k: self.issue[k] for k in ("repo_id", "base_commit", "goal", "allowed_scope", "acceptance_criteria", "required_checks")}
        issue = {"id": "issue-1", "identifier": "TEST-1", "project": {"id": "project-1"}, "state": {"name": "Todo", "type": "unstarted"},
                 "description": "```contract-master\n" + json.dumps(block) + "\n```", "updatedAt": self.issue["updated_at"],
                 "labels": [{"id": "l1", "name": "type:feature"}]}
        value = {"issue": issue, "children": [], "relations": [], "comments": []}
        value.update(updates)
        return value

    def test_provider_status_is_one_mapping(self):
        cases = {"completed": "done", "canceled": "canceled", "duplicate": "canceled", "started": "open", "unstarted": "open"}
        for state, status in cases.items():
            self.assertEqual(provider_status(state), status)

    def test_normalize_real_orca_directional_dependency_shape(self):
        inbound = {"type": "blocks", "direction": "inbound", "relationship": "blockedBy", "relatedIssue": {"id": "dependency"}}
        outbound = {"type": "blocks", "direction": "outbound", "relationship": "blocks", "relatedIssue": {"id": "child"}}
        self.assertEqual(normalize(self.full(relations=[inbound, outbound]))["dependencies"], ["dependency"])
        with self.assertRaises(ContractError): normalize(self.full(relations=[{"type": "blocks"}]))

    def test_normalize_keeps_only_repository_labels_and_requires_label_context(self):
        full = self.full()
        full["issue"]["labels"] += [{"id": "l2", "name": "repo:b"}, {"id": "l3", "name": "repo:a"}]
        self.assertEqual(normalize(full)["repo_labels"], ["repo:a", "repo:b"])
        del full["issue"]["labels"]
        with self.assertRaises(ContractError): normalize(full)

    def test_malformed_scope_edit_cannot_leave_stale_ready_task(self):
        self.start()
        full = self.full()
        full["issue"]["description"] = full["issue"]["description"].replace('"src", "tests"', '"secrets"')
        class Source:
            def project_issues(self, *args): return [{"id": "issue-1", "identifier": "TEST-1"}]
            def issue(self, *args): return full
        Intake(self.manager, Source(), "workspace").reconcile()
        with self.assertRaises(ContractError): self.manager.prepare_dispatch(self.task_id, self.token, self.runner)

    def test_missing_block_and_parent_remain_unqueued(self):
        full = self.full(children=[{"id": "child"}])
        full["issue"]["description"] = "Tracking work"
        class Source:
            def project_issues(self, *args): return [{"id": "issue-1", "identifier": "TEST-1"}]
            def issue(self, *args): return full
        result = Intake(self.manager, Source(), "workspace").reconcile()
        self.assertFalse(any(r["queued"] for r in result))
        self.assertIn("Tracking parent", result[0]["reason"])

    def reconcile_with(self, full):
        class Source:
            def project_issues(self, *args): return [{"id": "issue-1", "identifier": "TEST-1"}]
            def issue(self, *args): return full
        return Intake(self.manager, Source(), "workspace").reconcile()

    def test_needs_approval_holds_issue_without_comment(self):
        held = "Awaiting approval: remove the needs-approval label"
        full = self.full()
        full["issue"]["labels"].append({"id": "l2", "name": "Needs-Approval"})
        before = self.outbox_count()
        result = self.reconcile_with(full)
        self.assertEqual(result[0], {"queued": False, "issue": "TEST-1", "reason": held})
        self.assertEqual(self.outbox_count(), before)
        full["issue"]["labels"].pop()
        self.assertNotEqual(self.reconcile_with(full)[0].get("reason"), held)

    def test_needs_approval_added_back_blocks_queued_task(self):
        self.start()
        full = self.full()
        full["issue"]["labels"].append({"id": "l2", "name": "needs-approval"})
        self.reconcile_with(full)
        task = self.manager.task(self.task_id)
        self.assertTrue(task["needs_replan"])
        self.assertEqual(task["blocked"], "Awaiting approval: remove the needs-approval label")

    def test_missing_labels_still_reach_normal_triage(self):
        full = self.full()
        del full["issue"]["labels"]
        self.assertIn("Issue labels missing", self.reconcile_with(full)[0]["reason"])

    def test_non_list_labels_reach_normal_triage(self):
        full = self.full()
        full["issue"]["labels"] = {"bad": "shape"}
        self.assertIn("Issue labels missing", self.reconcile_with(full)[0]["reason"])

    def test_tracking_parent_and_manual_ops_remain_unqueued_without_comment(self):
        parent = self.full(children=[{"id": "child"}])
        parent["issue"]["description"] = "Tracking work"
        ops = self.full()
        ops["issue"]["labels"] = [{"id": "l1", "name": "type:ops"}]
        ops["issue"]["description"] = "Owner manual step"
        manual = self.full()
        manual["issue"]["labels"] = [{"id": "l2", "name": "manual"}]
        for full in (parent, ops, manual):
            before = self.outbox_count()
            result = self.reconcile_with(full)
            self.assertFalse(result[0]["queued"])
            self.assertEqual(self.outbox_count(), before)
        ops_with_block = self.full()
        ops_with_block["issue"]["labels"] = [{"id": "l1", "name": "type:ops"}]
        self.assertTrue(self.reconcile_with(ops_with_block)[0]["queued"])

    def test_linear_transport_status_reuses_lookup_and_blocks_closed(self):
        class StubOrca:
            def __init__(self, state):
                self.state, self.issues, self.calls = state, 0, []
                self.comments = []

            def issue(self, issue_id, workspace):
                self.issues += 1
                return {"issue": {"state": self.state}, "comments": self.comments}

            def call(self, *argv, body=None):
                self.calls.append((argv, body))
                return {"ok": True}

        entry = {"key": "k1", "issue": "TEST-1", "payload": json.dumps({"kind": "status", "state": "In Review"})}
        orca = StubOrca({"name": "In Progress", "type": "started"})
        LinearTransport(orca, "ws").send(entry)
        self.assertEqual(orca.issues, 1)
        self.assertEqual(orca.calls[0][0][:4], ("linear", "status", "set", "TEST-1"))

        orca = StubOrca({"name": "In Review", "type": "started"})
        self.assertEqual(LinearTransport(orca, "ws").send(entry), {"observed_state": "In Review"})
        self.assertEqual(orca.calls, [])

        orca = StubOrca({"name": "Done", "type": "completed"})
        with self.assertRaises(ContractError):
            LinearTransport(orca, "ws").send(entry)
        self.assertEqual(orca.issues, 1)

        comment = {"key": "c1", "issue": "TEST-1", "payload": json.dumps({"kind": "comment", "body": "PLAN"})}
        orca = StubOrca({"name": "Todo", "type": "unstarted"})
        transport = LinearTransport(orca, "ws")
        transport.send(comment)
        self.assertIn(transport.marker(comment), orca.calls[0][1])
        orca.comments.append({"id": "cm-1", "body": "PLAN\n\n" + transport.marker(comment)})
        self.assertEqual(transport.send(comment), {"comment_id": "cm-1", "reconciled": True})
        self.assertEqual(len(orca.calls), 1)

    def test_outbox_flush_all_drains_and_stops_on_offline_or_uncertain(self):
        outbox = Outbox(self.manager.store)
        outbox.enqueue("k1", "TEST-1", {"kind": "comment", "body": "one"})
        outbox.enqueue("k2", "TEST-1", {"kind": "comment", "body": "two"})
        linear = FakeLinear()
        self.assertEqual(outbox.flush_all(linear), {"delivered": 2, "status": "empty"})
        outbox.enqueue("k3", "TEST-1", {"kind": "comment", "body": "three"})
        linear.offline = True
        self.assertEqual(outbox.flush_all(linear), {"delivered": 0, "status": "offline"})
        linear.offline = False
        linear.lose_ack = True
        self.assertEqual(outbox.flush_all(linear), {"delivered": 0, "status": "uncertain"})

    def test_validate_issue_checks_read_only_without_mutating_state(self):
        full = self.full()
        full["issue"]["labels"].append({"id": "l2", "name": "needs-approval"})
        report = validate_issue(self.registry, full)
        self.assertTrue(report["valid"])
        self.assertTrue(report["awaiting_approval"])
        self.assertEqual(report["kind"], "executable")
        self.assertEqual(self.outbox_count(), 0)
        with self.manager.store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)

        bad_scope = self.full()
        bad_scope["issue"]["description"] = bad_scope["issue"]["description"].replace('"src", "tests"', '"secrets"')
        with self.assertRaises(ContractError):
            validate_issue(self.registry, bad_scope)

        parent_with_block = self.full(children=[{"id": "child"}])
        with self.assertRaises(ContractError):
            validate_issue(self.registry, parent_with_block)

        valid_parent = self.full(children=[{"id": "child"}])
        valid_parent["issue"]["description"] = "Tracking parent"
        self.assertEqual(validate_issue(self.registry, valid_parent)["kind"], "tracking")

    def test_only_open_incomplete_issues_get_triage_comments(self):
        for state, comments in (("completed", 0), ("canceled", 0), ("started", 1), ("backlog", 1)):
            with self.subTest(state=state):
                self.setUp()
                full = self.full()
                full["issue"]["description"] = "Human-written issue without an automation block"
                full["issue"]["state"]["type"] = state
                class Source:
                    def project_issues(self, *args): return [{"id": "issue-1", "identifier": "TEST-1"}]
                    def issue(self, *args): return full
                before = self.outbox_count()
                result = Intake(self.manager, Source(), "workspace").reconcile()
                self.assertFalse(result[0]["queued"])
                self.assertEqual(self.outbox_count() - before, comments)

    def test_every_reconcile_outcome_names_its_issue(self):
        """D3S-186: open and settled incomplete issues, a queued task and its reconsider revisit."""
        for state in ("completed", "backlog"):
            with self.subTest(state=state):
                self.setUp()
                full = self.full()
                full["issue"]["description"] = "Human-written issue without an automation block"
                full["issue"]["state"]["type"] = state
                result = self.reconcile_with(full)
                self.assertEqual([outcome["issue"] for outcome in result], ["TEST-1"])
        self.setUp()
        result = self.reconcile_with(self.full())
        self.assertTrue(result[0]["queued"])
        self.assertEqual([outcome["issue"] for outcome in result], ["TEST-1", "TEST-1"])

    def test_project_pagination_and_partial_reads(self):
        class Paged(Orca):
            def __init__(self): self.calls = 0
            def call(self, *args, **kwargs):
                self.calls += 1
                if self.calls == 1: return {"issues": [{"id": "1"}], "truncated": True, "meta": {"nextCursor": "opaque"}}
                return {"issues": [{"id": "2"}], "truncated": False}
        self.assertEqual([i["id"] for i in Paged().project_issues("project", "workspace")], ["1", "2"])
        class Partial(Orca):
            def call(self, *args, **kwargs): return {"issues": [], "meta": {"partial": True}}
        with self.assertRaises(ContractError): list(Partial().project_issues("p", "w"))
        class Truncated(Orca):
            def call(self, *args, **kwargs): return {"meta": {"sections": {"comments": {"hasMore": True}}}}
        with self.assertRaises(ContractError): Truncated().issue("i", "w")

    @staticmethod
    def orca_1_4_308_issue():
        """Meta observed from `orca linear issue D3S-199 --full` on Orca 1.4.308 (2026-12-15).

        Three levels deep: the depth-2 leaves set children.mayHaveMore although no cap
        was reached and every level read is complete (contract-master-v92).
        """
        return {
            "issue": {"id": "59ed29d2-db58-4459-8cdd-2098669cd61d", "identifier": "D3S-199"},
            "comments": [], "children": [{"identifier": "D3S-204", "mayHaveMore": True}],
            "attachments": [], "relations": [{"type": "blocks"}], "activity": [{}],
            "meta": {
                "requested": {"id": "D3S-199", "current": False, "include": {
                    "comments": True, "children": True, "attachments": True,
                    "relations": True, "activity": True}, "depth": 2},
                "partial": False, "includeErrors": [],
                "sections": {
                    "comments": {"returned": 0, "cap": 500, "capReached": False, "hasMore": False},
                    "children": {"returned": 10, "cap": 200, "capReached": False, "mayHaveMore": True},
                    "attachments": {"returned": 0, "cap": 100, "capReached": False, "hasMore": False},
                    "relations": {"returned": 1, "cap": 100, "capReached": False, "hasMore": False},
                    "activity": {"returned": 1, "cap": 250, "capReached": False, "hasMore": False},
                },
            },
        }

    def read_issue(self, result):
        class Fixed(Orca):
            def call(self, *args, **kwargs): return result
        return Fixed().issue("D3S-199", "workspace")

    def test_children_past_the_read_depth_are_complete_without_a_cap(self):
        """contract-master-v92: Orca 1.4.308 sets mayHaveMore at the depth limit."""
        result = self.orca_1_4_308_issue()
        self.assertIs(self.read_issue(result), result)

    def test_children_fail_closed_on_cap_or_missing_cap_flag(self):
        for value in (True, None):
            with self.subTest(capReached=value):
                result = self.orca_1_4_308_issue()
                children = result["meta"]["sections"]["children"]
                if value is None:
                    del children["capReached"]
                else:
                    children["capReached"] = value
                with self.assertRaises(ProviderError): self.read_issue(result)
        result = self.orca_1_4_308_issue()
        result["children"] = None
        with self.assertRaises(ProviderError): self.read_issue(result)

    def test_comments_and_relations_still_need_has_more_and_cap(self):
        for section in ("comments", "relations"):
            for key in ("hasMore", "capReached"):
                with self.subTest(section=section, key=key):
                    result = self.orca_1_4_308_issue()
                    result["meta"]["sections"][section][key] = True
                    with self.assertRaises(ProviderError): self.read_issue(result)

    def outbox_count(self):
        with self.manager.store.transaction() as db:
            return db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    def test_dependency_read_outage_neither_comments_nor_fences_task(self):
        self.start()
        relation = {"type": "blocks", "direction": "inbound", "relationship": "blockedBy", "relatedIssue": {"id": "dep-1", "identifier": "TEST-2"}}
        full = self.full(relations=[relation])
        class Source:
            def project_issues(self, *args): return [{"id": "issue-1", "identifier": "TEST-1"}]
            def issue(self, identifier, *args):
                if identifier == "TEST-2": raise ProviderError("Incomplete issue context")
                return full
        before = self.outbox_count()
        result = Intake(self.manager, Source(), "workspace").reconcile()
        self.assertTrue(result[0]["retry"])
        self.assertEqual(self.outbox_count(), before)
        task = self.manager.task(self.task_id)
        self.assertEqual((task["needs_replan"], task["blocked"]), (False, None))

    def test_issue_read_outage_skips_only_that_issue(self):
        full = self.full()
        class Source:
            def project_issues(self, *args): return [{"id": "issue-0", "identifier": "TEST-0"}, {"id": "issue-1", "identifier": "TEST-1"}]
            def issue(self, identifier, *args):
                if identifier == "TEST-0": raise ProviderError("timeout")
                return full
        result = Intake(self.manager, Source(), "workspace").reconcile()
        self.assertTrue(result[0]["retry"])
        self.assertTrue(result[1]["queued"])

    def test_failed_refresh_cannot_queue_old_snapshot_when_dependency_completes(self):
        old = dict(self.issue, dependencies=["dep-old"])
        self.assertFalse(self.manager.intake(old)["queued"])
        self.manager.dependency("dep-old", "done", self.issue["updated_at"])
        current = self.full(relations=[{
            "type": "blocks", "direction": "inbound", "relationship": "blockedBy",
            "relatedIssue": {"id": "dep-new", "identifier": "TEST-3"}}])
        current["issue"]["updatedAt"] = "2026-10-26T00:00:00.000Z"
        other = copy.deepcopy(self.full())
        other["issue"].update(id="issue-2", identifier="TEST-2")

        class Source:
            def project_issues(self, *args):
                return [{"id": "issue-1", "identifier": "TEST-1"},
                        {"id": "issue-2", "identifier": "TEST-2"}]

            def issue(self, identifier, *args):
                if identifier == "TEST-3":
                    raise ProviderError("dependency read failed")
                return current if identifier == "TEST-1" else other

        result = Intake(self.manager, Source(), "workspace").reconcile()
        self.assertTrue(result[0]["retry"])
        self.assertTrue(result[1]["queued"])
        with self.manager.store.transaction() as db:
            self.assertEqual([row[0] for row in db.execute("SELECT issue FROM tasks")], ["issue-2"])
            snapshot = json.loads(db.execute("SELECT data FROM snapshots WHERE issue='issue-1'").fetchone()[0])
        self.assertEqual(snapshot["dependencies"], ["dep-old"])

    def test_orca_failures_are_provider_errors(self):
        with self.assertRaises(ProviderError): Orca("contract-master-missing-orca-binary").call("status")
        class Partial(Orca):
            def call(self, *args, **kwargs): return {"issues": [], "meta": {"partial": True}}
        with self.assertRaises(ProviderError): list(Partial().project_issues("p", "w"))
        class Truncated(Orca):
            def call(self, *args, **kwargs): return {"meta": {"sections": {"comments": {"hasMore": True}}}}
        with self.assertRaises(ProviderError): Truncated().issue("i", "w")

    def test_provider_requires_codex_approval_and_merge_on_exact_head(self):
        url = "https://github.com/example/repo/pull/1"
        provider = CodexProvider()
        receipt = provider.confirm(REPO, url, B, CODEX)
        self.assertEqual((receipt["merged_commit"], receipt["reviewer"], receipt["merger"]), (C, CODEX["login"], CODEX["login"]))
        cases = (("head", A), ("merged", False), ("merger", {"login": "person", "type": "User"}),
                 ("merger", {"login": "other-bot[bot]", "type": "Bot"}), ("reviews", []),
                 ("reviews", [codex_review("CHANGES_REQUESTED")]), ("reviews", [codex_review("APPROVED", A)]))
        for field, value in cases:
            provider = CodexProvider(); setattr(provider, field, value)
            with self.assertRaises(ContractError): provider.confirm(REPO, url, B, CODEX)
        with self.assertRaises(ContractError): CodexProvider().confirm(REPO, "https://github.com/other/repo/pull/1", B, CODEX)
        for identity in (None, {}, {"login": "codex-bot[bot]"}):
            with self.assertRaises(ContractError): CodexProvider().confirm(REPO, url, B, identity)

    def test_human_approval_is_optional_but_change_request_vetoes(self):
        url = "https://github.com/example/repo/pull/1"
        provider = CodexProvider()
        provider.reviews = [codex_review("APPROVED"), human_review("APPROVED")]
        self.assertEqual(provider.confirm(REPO, url, B, CODEX)["merger"], CODEX["login"])
        provider.reviews = [codex_review("APPROVED"), human_review("CHANGES_REQUESTED")]
        with self.assertRaises(ContractError): provider.confirm(REPO, url, B, CODEX)
        provider.reviews = [codex_review("APPROVED"), human_review("CHANGES_REQUESTED"), human_review("APPROVED")]
        self.assertEqual(provider.confirm(REPO, url, B, CODEX)["merger"], CODEX["login"])

    def test_merge_without_a_merge_commit_is_refused(self):
        provider = CodexProvider()
        get = provider.get
        provider.get = lambda path: dict(get(path), merge_commit_sha=None) if "/reviews" not in path else get(path)
        with self.assertRaises(ContractError): provider.confirm(REPO, "https://github.com/example/repo/pull/1", B, CODEX)

    def test_null_merged_by_is_a_clean_refusal(self):
        provider = CodexProvider(); provider.merger = None
        with self.assertRaises(ContractError): provider.confirm(REPO, "https://github.com/example/repo/pull/1", B, CODEX)

    def test_newer_dismissed_review_invalidates_old_approval(self):
        provider = CodexProvider(); provider.reviews = [codex_review("APPROVED"), codex_review("DISMISSED")]
        with self.assertRaises(ContractError): provider.confirm(REPO, "https://github.com/example/repo/pull/1", B, CODEX)

