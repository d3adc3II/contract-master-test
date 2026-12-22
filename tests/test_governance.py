import argparse
import base64
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contract_master import brief, github, github_app, governance
from contract_master.__main__ import review_merge, summarize_reviews
from contract_master.contracts import ROOT, ContractError, ProviderError
from contract_master.store import Store
from contract_master.turns import TurnLease
from support import A, B, C, FakeApp, FakeCheckout, WorkflowFixture

KEY = "example/repo#1"
MB = "d" * 40


def pull(number=1, state="open", draft=False, merged=False, head=A, base="main",
         author=("person", "User"), repo="example/repo", merged_at=None):
    return {"number": number, "state": state, "draft": draft, "merged": merged,
            "merged_at": merged_at, "html_url": "https://github.com/example/repo/pull/" + str(number),
            "user": {"login": author[0], "type": author[1]},
            "head": {"sha": head, "ref": "topic", "repo": {"full_name": repo}},
            "base": {"ref": base}}


def registry():
    return {
        "version": "1.0", "automation_enabled": True, "linear_workspace": "workspace",
        "reviewed_master_commits": [],
        "repositories": {"example/repo": {
            "url": "https://github.com/example/repo",
            "base_ref": "origin/main",
            "checks": {
                "unit": {"argv": ["python3", "-c", "print('ok')"], "timeout_seconds": 30},
                "other": {"argv": ["python3", "-c", "print('other')"]}},
            "merge_gate_audited": True,
            "merge_identity": {"login": "codex-bot[bot]", "type": "Bot"},
            "github_apps": {
                "pr": {"slug": "orca-bot", "app_id": 6, "installation_id": 2,
                       "key_reference": "op://vault/pr/key"},
                "merge": {"slug": "codex-bot", "app_id": 7, "installation_id": 3,
                          "key_reference": "op://vault/merge/key"}},
            "governance_review": {
                "enabled": True,
                "authors": [{"login": "person", "type": "User"}],
                "allowed_paths": ["config/registry.json", "docs/onboarding", "docs/knowledge"],
                "registry_fields": ["allowed_scope", "checks", "documentation_entrypoints",
                                    "dependency_versions"],
                "checks": ["unit"]},
        }},
    }


def scan_registry():
    base = registry()
    base["repositories"]["example/repo"]["governance_review"]["authors"] = [
        {"login": "d3adc3II", "type": "User"}]
    base["repositories"]["d3-corp/corp-integrated-dashboard"] = {
        "url": "https://github.com/d3-corp/corp-integrated-dashboard",
        "base_ref": "origin/main",
        "allowed_scope": ["README.md", "docs"],
        "checks": {"typecheck": {"argv": ["python3", "-c", "print('typecheck')"]}},
    }
    return base


class ScanAPI:
    """REST-shaped read-only GitHub double for governance.scan."""

    def __init__(self, pulls, files, contents, tip, merge_base):
        self.pulls, self.files, self.contents = pulls, files, contents
        self.tip, self.merge_base = tip, merge_base
        self.calls = []

    def __call__(self, path):
        self.calls.append(path)
        if path.startswith("repos/example/repo/pulls?state=open"):
            return [self.pulls[number] for number in sorted(self.pulls)
                    if self.pulls[number].get("state", "open") == "open"]
        if "/pulls/" in path and path.endswith("/files?per_page=100&page=1"):
            number = int(path.split("/pulls/")[1].split("/")[0])
            return self.files[number][:100]
        if "/pulls/" in path and path.endswith("/files?per_page=100&page=2"):
            number = int(path.split("/pulls/")[1].split("/")[0])
            return self.files[number][100:200]
        if path.startswith("repos/example/repo/pulls/"):
            return self.pulls[int(path.rsplit("/", 1)[1])]
        if path.startswith("repos/example/repo/compare/"):
            return {"merge_base_commit": {"sha": self.merge_base}}
        if path.startswith("repos/example/repo/commits/"):
            return {"sha": self.tip}
        if path.startswith("repos/example/repo/contents/"):
            target = path.split("/contents/", 1)[1].split("?", 1)[0]
            ref = path.split("ref=", 1)[1]
            return {"encoding": "base64",
                    "content": base64.b64encode(self.contents[(target, ref)].encode()).decode()}
        raise AssertionError("unexpected path " + path)


class GapAPI:
    """REST-shaped GitHub double for governance.gaps."""

    def __init__(self, head, tip, commits, pulls, files=None, error=None):
        self.head, self.tip, self.commits = head, tip, commits
        self.pulls, self.files, self.error = pulls, files, error

    def __call__(self, path):
        if self.error and "/compare/" in path:
            raise ProviderError(self.error)
        if "/compare/" in path:
            value = {"commits": self.commits, "ahead_by": len(self.commits)}
            if self.files is not None:
                value["files"] = self.files
            return value
        if "/commits/" in path and path.endswith("/pulls"):
            sha = path.split("/commits/")[1].split("/")[0]
            return self.pulls.get(sha, [])
        if "/commits/" in path:
            return {"sha": self.tip}
        raise AssertionError("unexpected path " + path)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class GovernanceFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "state.sqlite3"
        self.store = Store(self.database)
        self.clock = Clock()
        self.registry = registry()
        self.lease = TurnLease(self.store, self.clock).start()["lease"]
        self.gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease,
                                         checkout=FakeCheckout(B))
        self.pull = pull()

    def intake(self, **overrides):
        arguments = {"repo_id": "example/repo", "pull": copy.deepcopy(self.pull),
                     "files": ["docs/knowledge/note.md"], "base_sha": B}
        arguments.update(overrides)
        arguments["pull"] = github.parse_pull(arguments["pull"])
        return self.gov.intake(**arguments)

    def evidence(self, record, verdict="pass", passed=True):
        return {
            "version": "1.0", "key": record["key"], "author": "codex",
            "head_sha": record["head_sha"], "base_sha": record["base_sha"], "verdict": verdict,
            "acceptance_evidence": [{"criterion": item, "passed": passed, "evidence": "reviewed"}
                                    for item in record["criteria"]],
            "checks": [{"id": check_id, "commit": record["head_sha"], "passed": passed,
                        "evidence": "independent check output"} for check_id in record["checks"]],
            "corrections": [] if verdict == "pass" else ["Correct the policy wording"],
            "diff_evidence": "git diff base..head reviewed independently",
        }

    def verified(self, verdict="pass"):
        record = self.intake()
        return self.gov.verify(record["key"], self.evidence(record, verdict))

    def app(self):
        app = FakeApp(login="codex-bot[bot]", app_id=7)
        app.pulls[1] = copy.deepcopy(self.pull)
        return app

    def merge(self, app, base=B, checkout=None):
        app.base_tip = base
        if checkout is not None:
            self.gov.checkout = FakeCheckout(checkout)
        return self.gov.merge(KEY, app, app.get)

    def waiting_merge(self, app, base=B, on_sleep=None):
        clock = {"now": 0.0, "sleeps": 0}

        def sleep(seconds):
            clock["now"] += seconds
            clock["sleeps"] += 1
            if on_sleep:
                on_sleep(clock["sleeps"])

        app.base_tip = base
        return self.gov.merge(KEY, app, app.get, clock=lambda: clock["now"], sleep=sleep)


class IntakeTests(GovernanceFixture):
    def test_eligible_intake_creates_verifying_record(self):
        record = self.intake()
        self.assertEqual(record["phase"], "verifying")
        self.assertEqual(record["key"], KEY)
        self.assertEqual(record["url"], "https://github.com/example/repo/pull/1")
        self.assertEqual(record["files"], ["docs/knowledge/note.md"])
        self.assertEqual(record["changes"], [])
        self.assertEqual(record["checks"],
                         {"unit": {"argv": ["python3", "-c", "print('ok')"], "timeout_seconds": 30}})
        self.assertEqual(len(record["criteria"]), 2)
        self.assertEqual(len(record["history"]), 1)
        self.assertEqual(len(self.gov.list()), 1)

    def test_intake_rejects_non_string_files(self):
        with self.assertRaises(ContractError):
            self.intake(files=[{"filename": "docs/knowledge/note.md"}])
        self.assertEqual(self.gov.list(), [])

    def test_second_intake_of_same_head_is_a_noop(self):
        first = self.intake()
        second = self.intake()
        self.assertEqual(first, second)
        self.assertEqual(len(second["history"]), 1)

    def test_closed_unmerged_pr_is_recorded_closed(self):
        record = self.intake(pull=pull(state="closed"))
        self.assertEqual(record["phase"], "closed")
        self.assertEqual(record["closed_state"], "closed")
        self.assertEqual(self.intake(pull=pull(state="closed"))["phase"], "closed")

    def test_merged_after_verifying_is_closed_outside_with_evidence(self):
        record = self.verified("changes")
        closed = self.intake(pull=pull(state="closed", merged=True,
                                       merged_at="2026-11-01T00:00:00Z"))
        self.assertEqual(closed["phase"], "closed")
        self.assertEqual(closed["reason"], "Merged outside the governance path")
        self.assertEqual(closed["verification"], record["verification"])
        self.assertEqual(closed["changes"], record["changes"])
        self.assertEqual(closed["closed_state"], "merged")
        self.assertIsNotNone(closed["closed_at"])

    def test_merged_after_awaiting_merge_keeps_resumable_record(self):
        self.verified()
        record = self.gov.get(KEY)
        self.gov._step(KEY, record["head_sha"], "check", "posted")
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "awaiting_merge")
        self.assertTrue(record["merge_steps"])
        closed = self.intake(pull=pull(state="closed", merged=True,
                                       merged_at="2026-11-01T00:00:00Z"))
        self.assertEqual(closed["phase"], "awaiting_merge")
        self.assertEqual(closed["verification"], record["verification"])
        self.assertEqual(closed["merge_steps"], record["merge_steps"])

    def test_a_merged_pr_with_recorded_merge_steps_stays_under_review(self):
        record = self.intake()
        self.gov._step(KEY, A, "check", A)
        merged = self.intake(pull=pull(state="closed", merged=True, merged_at="2026-11-01T00:00:00Z"))
        self.assertEqual(merged, dict(record, merge_steps={"check": A}))

    def test_closed_unmerged_keeps_evidence(self):
        self.verified()
        record = self.gov.get(KEY)
        self.gov._step(KEY, record["head_sha"], "check", "posted")
        record = self.gov.get(KEY)
        self.assertTrue(record["merge_steps"])
        closed = self.intake(pull=pull(state="closed"))
        self.assertEqual(closed["phase"], "closed")
        self.assertEqual(closed["reason"], "PR is closed")
        self.assertEqual(closed["verification"], record["verification"])
        self.assertEqual(closed["merge_steps"], record["merge_steps"])

    def test_closed_ineligible_is_not_an_open_review(self):
        record = self.intake(files=["README.md"])
        self.assertEqual(record["phase"], "ineligible")
        closed = self.intake(files=["README.md"],
                             pull=pull(state="closed", merged=True,
                                       merged_at="2026-11-01T00:00:00Z"))
        with self.store.transaction(write=False) as db:
            rows = brief.review_rows(db)
        self.assertNotIn(KEY, [row["key"] for row in rows])
        summary = summarize_reviews([closed])
        self.assertEqual(summary["rows"], [])
        self.assertEqual(summary["closed"]["ineligible"], 1)

    def test_closed_ineligible_keeps_reason_and_state(self):
        record = self.intake(files=["README.md"])
        self.assertEqual(record["phase"], "ineligible")
        closed = self.intake(files=["README.md"],
                             pull=pull(state="closed", merged=True,
                                       merged_at="2026-11-01T00:00:00Z"))
        self.assertEqual(closed["phase"], "ineligible")
        self.assertEqual(closed["reason"], record["reason"])
        self.assertEqual(closed["closed_state"], "merged")
        self.assertIsNotNone(closed["closed_at"])

    def test_base_move_does_not_append_history(self):
        first = self.intake()
        self.clock.now += 1
        moved = self.intake(base_sha=C)
        self.assertEqual(len(first["history"]), 1)
        self.assertEqual(len(moved["history"]), 1)
        self.assertEqual(moved["base_sha"], C)
        self.assertEqual(moved["history"][0]["head_sha"], A)
        self.assertEqual(moved["history"][0]["base_sha"], C)
        self.assertEqual(moved["history"][0]["at"], first["history"][0]["at"])

    def test_escalated_base_move_does_not_append_history(self):
        record = self.verified("changes")
        second = self.evidence(record, "changes")
        second["corrections"] = ["Also correct the onboarding example"]
        escalated = self.gov.verify(KEY, second)
        self.assertEqual(escalated["phase"], "escalated")
        before = len(escalated["history"])
        observed = self.intake(base_sha=C)
        self.assertEqual(observed["phase"], "escalated")
        self.assertEqual(len(observed["history"]), before)
        self.assertEqual(observed["base_sha"], C)

    def test_escalated_record_records_closed_pr_without_rewriting(self):
        record = self.verified("changes")
        second = self.evidence(record, "changes")
        second["corrections"] = ["Also correct the onboarding example"]
        escalated = self.gov.verify(KEY, second)
        self.clock.now += 1
        closed = self.intake(pull=pull(state="closed", merged=True,
                                       merged_at="2026-11-25T00:00:00Z"), base_sha=C)
        self.assertEqual(closed["phase"], "escalated")
        self.assertEqual(closed["closed_state"], "merged")
        self.assertEqual(closed["closed_at"], self.clock.now)
        self.assertEqual(closed["history"], escalated["history"])
        self.assertEqual(closed["base_sha"], escalated["base_sha"])
        self.assertEqual(self.gov.get(KEY)["closed_state"], "merged")
        self.clock.now += 1
        again = self.intake(pull=pull(state="closed", merged=True,
                                      merged_at="2026-11-25T00:00:00Z"), base_sha=C)
        self.assertEqual(again["closed_at"], closed["closed_at"])
        reopened = self.intake(base_sha=C)
        self.assertEqual(reopened["phase"], "escalated")
        self.assertIsNone(reopened["closed_at"])
        self.assertIsNone(reopened["closed_state"])
        self.assertIsNone(self.gov.get(KEY)["closed_at"])

    def test_merged_record_is_never_rewritten(self):
        record = self.verified()
        app = self.app()
        merged = self.merge(app)
        self.assertEqual(merged["phase"], "merged")
        head = record["head_sha"]
        self.assertEqual(app.texts[-1], ("approve", "Independent verification (Codex) passed for " + head))
        self.assertTrue(app.texts[-2][1].startswith("Codex verified " + head + " for " + record["key"] + ". "))
        self.assertEqual(app.texts[-2][2], "codex")
        reopened = self.intake(pull=pull(state="closed", merged=True, merged_at="2026-11-01T00:00:00Z"))
        self.assertEqual(reopened["phase"], "merged")
        self.assertEqual(reopened["merge_receipt"], merged["merge_receipt"])

    def test_unregistered_repository_and_disabled_block_raise(self):
        with self.assertRaises(ContractError):
            self.intake(repo_id="other/repo")
        self.assertEqual(self.gov.list(), [])
        blocked = copy.deepcopy(self.registry)
        blocked["repositories"]["example/repo"]["governance_review"]["enabled"] = False
        disabled = governance.Governance(self.store, blocked, self.clock, lease=self.lease)
        with self.assertRaises(ContractError):
            disabled.intake("example/repo", github.parse_pull(self.pull),
                            ["docs/knowledge/note.md"], B)
        self.assertEqual(self.gov.list(), [])

    def test_ineligible_reasons_are_recorded(self):
        cases = {
            "draft": (pull(draft=True), ["docs/knowledge/note.md"], "Draft PR"),
            "fork": (pull(repo="someone/fork"), ["docs/knowledge/note.md"], "Fork"),
            "author": (pull(author=("stranger", "User")), ["docs/knowledge/note.md"], "Author"),
            "base": (pull(base="develop"), ["docs/knowledge/note.md"], "Base ref"),
            "outside": (pull(), ["README.md"], "README.md"),
        }
        for name, (value, files, text) in cases.items():
            with self.subTest(name=name):
                self.setUp()
                record = self.intake(pull=value, files=files)
                self.assertEqual(record["phase"], "ineligible")
                self.assertIn(text, record["reason"])

    def test_owner_merge_label_makes_pr_ineligible(self):
        labelled = dict(pull(), labels=[{"name": "documentation"}, {"name": "owner-merge"}])
        record = self.intake(pull=labelled)
        self.assertEqual(record["phase"], "ineligible")
        self.assertEqual(record["reason"], "Owner merges this PR")

    def test_unlabelled_and_other_labels_stay_eligible(self):
        cases = {"no labels key": pull(),
                 "empty labels": dict(pull(), labels=[]),
                 "other labels": dict(pull(), labels=[{"name": "documentation"},
                                                      {"name": "owner-merge-later"}])}
        for name, value in cases.items():
            with self.subTest(name=name):
                self.setUp()
                self.assertEqual(self.intake(pull=value)["phase"], "verifying")

    def test_removing_owner_merge_label_makes_pr_eligible_again(self):
        labelled = dict(pull(), labels=[{"name": "owner-merge"}])
        self.assertEqual(self.intake(pull=labelled)["phase"], "ineligible")
        record = self.intake(pull=dict(pull(), labels=[]))
        self.assertEqual(record["phase"], "verifying")
        self.assertIsNone(record["reason"])

    def test_forbidden_registry_changes_are_ineligible(self):
        def merge_identity(head):
            head["repositories"]["example/repo"]["merge_identity"] = {"login": "x", "type": "Bot"}

        def automation(head):
            head["automation_enabled"] = False

        def add_repository(head):
            head["repositories"]["other/repo"] = copy.deepcopy(head["repositories"]["example/repo"])

        def governance_block(head):
            head["repositories"]["example/repo"]["governance_review"]["checks"] = ["other"]

        cases = {"merge_identity": (merge_identity, "merge_identity"),
                 "automation_enabled": (automation, "automation_enabled"),
                 "new repository": (add_repository, "added repository"),
                 "governance_review": (governance_block, "governance_review")}
        for name, (mutate, text) in cases.items():
            with self.subTest(name=name):
                self.setUp()
                head = copy.deepcopy(self.registry)
                mutate(head)
                record = self.intake(files=["config/registry.json"], head_registry=head,
                                     merge_base_registry=self.registry)
                self.assertEqual(record["phase"], "ineligible")
                self.assertIn(text, record["reason"])

    def test_malformed_registry_shapes_are_ineligible(self):
        shapes = []
        for value in (["bad"], "bad", 3, None):
            head = copy.deepcopy(self.registry)
            head["repositories"]["example/repo"] = value
            shapes.append(head)
        bad_repos = copy.deepcopy(self.registry)
        bad_repos["repositories"] = []
        shapes.append(bad_repos)
        shapes.append([])
        for head in shapes:
            with self.subTest(head=head):
                record = self.intake(files=["config/registry.json"], head_registry=head,
                                     merge_base_registry=self.registry)
                self.assertEqual(record["phase"], "ineligible")
                self.assertTrue(record["reason"])

    def test_head_registry_problems_are_ineligible(self):
        missing = self.intake(files=["config/registry.json"], merge_base_registry=self.registry)
        self.assertEqual(missing["phase"], "ineligible")
        self.assertIn("unavailable", missing["reason"])
        not_object = self.intake(files=["config/registry.json"], head_registry=[],
                                 merge_base_registry=self.registry)
        self.assertEqual(not_object["phase"], "ineligible")
        self.assertIn("not a JSON object", not_object["reason"])

    def test_allowed_check_change_keeps_base_argv_and_adds_criterion(self):
        head = copy.deepcopy(self.registry)
        head["repositories"]["example/repo"]["checks"]["unit"]["argv"] = ["python3", "-c", "print('new')"]
        record = self.intake(files=["config/registry.json"], head_registry=head,
                             merge_base_registry=self.registry)
        self.assertEqual(record["phase"], "verifying")
        self.assertEqual(record["checks"]["unit"]["argv"], ["python3", "-c", "print('ok')"])
        self.assertEqual(record["changes"][0]["field"], "checks")
        self.assertTrue(any("Check argv change" in item for item in record["criteria"]))
        self.assertTrue(any("Documentation matches" in item for item in record["criteria"]))


class ContractMasterAllowedPathsTests(GovernanceFixture):
    """Contract-master's own governance paths come from the real registry entry."""

    EXPECTED_ALLOWED_PATHS = [
        "README.md",
        "config/registry.json",
        "docs/knowledge",
        "docs/onboarding",
        "docs/operations/HANDOFF.md",
        "docs/operations/d3s-99-review.md",
        "docs/plans",
        "tests",
    ]

    def setUp(self):
        super().setUp()
        entry = json.loads((ROOT / "config/registry.json").read_text())[
            "repositories"]["d3hl/contract-master"]["governance_review"]
        self.allowed = list(entry["allowed_paths"])
        self.registry["repositories"]["example/repo"]["governance_review"]["allowed_paths"] = (
            self.allowed)
        self.gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease)

    def test_registry_allows_exactly_the_low_risk_paths(self):
        self.assertEqual(sorted(self.allowed), self.EXPECTED_ALLOWED_PATHS)

    def test_docs_plans_change_is_eligible(self):
        record = self.intake(files=["docs/plans/x.md"])
        self.assertEqual(record["phase"], "verifying")

    def test_tests_change_is_eligible(self):
        record = self.intake(files=["tests/test_x.py"])
        self.assertEqual(record["phase"], "verifying")

    def test_handoff_change_is_eligible(self):
        record = self.intake(files=["docs/operations/HANDOFF.md"])
        self.assertEqual(record["phase"], "verifying")

    def test_high_risk_paths_stay_ineligible(self):
        for name in ("docs/policies/workflow.md", "AGENTS.md",
                     ".claude/skills/x/SKILL.md", "contract_master/x.py",
                     # Review, coordinator and activation controls stay human-merged.
                     "docs/operations/pilot.md", "docs/operations/verifier-prompt.md",
                     "docs/operations/coordinator-prompt.md",
                     "docs/operations/coordinator-phases.md", "docs/operations/orca.md",
                     "docs/operations/verification.md",
                     "docs/operations/runner-verification.md",
                     "docs/operations/linear-status-audit.md",
                     "docs/operations/worker-host.md", "docs/operations/history.md",
                     "docs/operations/new.md",
                     # Scripts run on hosts (bot precheck, provisioning).
                     "scripts/bot_precheck.py", "scripts/setup.sh", "scripts/x.sh"):
            with self.subTest(name=name):
                self.setUp()
                record = self.intake(files=[name])
                self.assertEqual(record["phase"], "ineligible")
                self.assertTrue(record["reason"].startswith(
                    "Changed file is outside the governance allowed paths:"))
                self.assertIn(name, record["reason"])


class MergeBaseTests(GovernanceFixture):
    def setUp(self):
        super().setUp()
        self.trusted = scan_registry()
        self.trusted["repositories"]["example/repo"]["checks"]["unit"]["timeout_seconds"] = 600
        self.merge_base = copy.deepcopy(self.trusted)
        self.merge_base["repositories"]["example/repo"].pop("governance_review")
        self.merge_base["repositories"]["example/repo"]["checks"]["unit"]["timeout_seconds"] = 120
        self.head = copy.deepcopy(self.merge_base)
        self.head["repositories"]["d3-corp/corp-integrated-dashboard"]["allowed_scope"] = [
            "README.md", "docs", "src", "server", "package.json", "package-lock.json"]
        self.gov = governance.Governance(self.store, self.trusted, self.clock, lease=self.lease)
        self.pull = pull(author=("d3adc3II", "User"))
        self.files = ["config/registry.json", "docs/onboarding/repositories.md"]

    def intake(self, trusted=None):
        engine = (governance.Governance(self.store, trusted, self.clock, lease=self.lease)
                  if trusted is not None else self.gov)
        return engine.intake("example/repo", github.parse_pull(self.pull), self.files, B,
                             head_registry=self.head, merge_base_registry=self.merge_base,
                             merge_base_sha=MB)

    def test_old_base_pr_is_evaluated_from_its_merge_base(self):
        record = self.intake()
        self.assertEqual(record["phase"], "verifying")
        self.assertEqual(record["merge_base_sha"], MB)
        self.assertEqual(record["checks"]["unit"]["timeout_seconds"], 600)
        self.assertEqual(len(record["changes"]), 1)
        change = record["changes"][0]
        self.assertEqual((change["repo"], change["field"]),
                         ("d3-corp/corp-integrated-dashboard", "allowed_scope"))
        self.assertEqual(change["before"], ["README.md", "docs"])
        self.assertEqual(change["after"], ["README.md", "docs", "src", "server", "package.json",
                                           "package-lock.json"])
        scope = [item for item in record["criteria"]
                 if "Scope change for d3-corp/corp-integrated-dashboard" in item]
        self.assertEqual(len(scope), 1)

    def test_base_change_to_same_field_is_ineligible(self):
        trusted = copy.deepcopy(self.trusted)
        trusted["repositories"]["d3-corp/corp-integrated-dashboard"]["allowed_scope"] = [
            "README.md", "docs", "already"]
        record = self.intake(trusted)
        self.assertEqual(record["phase"], "ineligible")
        self.assertIn("conflicts with base changes since the PR branched", record["reason"])

    def test_governance_review_change_relative_to_merge_base_is_ineligible(self):
        self.head = copy.deepcopy(self.merge_base)
        self.head["repositories"]["example/repo"]["governance_review"] = {
            "enabled": True, "authors": [{"login": "d3adc3II", "type": "User"}],
            "allowed_paths": ["config/registry.json"], "registry_fields": ["allowed_scope"],
            "checks": ["unit"]}
        record = self.intake()
        self.assertEqual(record["phase"], "ineligible")
        self.assertIn("governance_review", record["reason"])


class ChangedPathsTests(unittest.TestCase):
    @staticmethod
    def declaring(count):
        return github.parse_pull(dict(pull(), changed_files=count))

    def test_rename_collects_both_paths(self):
        paths = governance.changed_paths(
            self.declaring(1),
            [{"filename": "docs/knowledge/x.py", "previous_filename": "contract_master/x.py"}])
        self.assertEqual(paths, ["docs/knowledge/x.py", "contract_master/x.py"])

    def test_malformed_or_incomplete_lists_raise(self):
        cases = [
            (1, [{"filename": "a"}, "bad"]),
            (1, ["bad"]),
            (1, [{"filename": 3}]),
            (1, [{"filename": "a", "previous_filename": 3}]),
            (None, [{"filename": "a"}]),
            (3000, [{"filename": "a"}]),
            (2, [{"filename": "a"}]),
            (True, [{"filename": "a"}]),
            (1, {"filename": "a"}),
        ]
        for count, files in cases:
            with self.subTest(count=count, files=files):
                with self.assertRaises(ProviderError):
                    governance.changed_paths(self.declaring(count), files)

    def test_a_list_as_long_as_github_returns_may_be_cut(self):
        for limit, field, items, read in (
                (3000, "changed_files", [{"filename": "a"}] * 3000, governance.changed_paths),
                (250, "commits", [{"sha": A}] * 250, governance.pr_commits)):
            with self.subTest(field=field):
                with self.assertRaisesRegex(ProviderError, "Incomplete PR"):
                    read(github.parse_pull(dict(pull(), **{field: limit})), items)
                self.assertEqual(len(read(github.parse_pull(dict(pull(), **{field: limit - 1})), items[1:])),
                                 limit - 1)


class ReaderTests(unittest.TestCase):
    def test_registry_at_rejects_invalid_json(self):
        reads = github.RepoReads("https://github.com/example/repo", lambda path: {
            "encoding": "base64", "content": base64.b64encode(b"not json").decode()})
        with self.assertRaises(ProviderError):
            governance._registry_at(reads, A)

    def test_gh_get_wraps_timeout_and_bad_json(self):
        with mock.patch("contract_master.github.subprocess.run",
                        side_effect=subprocess.TimeoutExpired("gh", 45)):
            with self.assertRaises(ProviderError):
                github.gh_get("x")
        completed = subprocess.CompletedProcess(["gh"], 0, stdout="not json", stderr="")
        with mock.patch("contract_master.github.subprocess.run", return_value=completed):
            with self.assertRaises(ProviderError):
                github.gh_get("x")


class ScanTests(GovernanceFixture):
    def setUp(self):
        super().setUp()
        self.registry = scan_registry()
        self.gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease,
                                         checkout=FakeCheckout(B))
        head = copy.deepcopy(self.registry)
        head["repositories"]["d3-corp/corp-integrated-dashboard"]["allowed_scope"] = [
            "README.md", "docs", "src", "server", "package.json", "package-lock.json"]
        self.contents = {("config/registry.json", A): json.dumps(head),
                         ("config/registry.json", MB): json.dumps(self.registry)}
        self.pulls, self.files = {}, {}
        for number in range(1, 10):
            self.pulls[number] = pull(number=number, author=("d3adc3II", "User"))
        self.pulls[1]["changed_files"] = 2
        self.files[1] = [{"filename": "config/registry.json"},
                         {"filename": "docs/onboarding/repositories.md"}]
        self.pulls[2]["changed_files"] = 150
        self.files[2] = [{"filename": "docs/knowledge/note-%03d.md" % index}
                         for index in range(150)]
        self.pulls[3]["changed_files"] = 1
        self.files[3] = [{"filename": "docs/knowledge/moved.py",
                          "previous_filename": "contract_master/moved.py"}]
        self.pulls[4]["changed_files"] = 2
        self.files[4] = [{"filename": "docs/knowledge/note.md"}, "bad"]
        self.pulls[5]["changed_files"] = 3000
        self.files[5] = [{"filename": "docs/knowledge/note.md"}]
        self.pulls[6]["changed_files"] = 2
        self.files[6] = [{"filename": "docs/knowledge/note.md"}]
        self.pulls[7]["changed_files"] = 1
        self.files[7] = [{"filename": "docs/knowledge/note.md"}]
        self.pulls[8] = pull(number=8, head=C, author=("d3adc3II", "User"))
        self.pulls[8]["changed_files"] = 1
        self.files[8] = [{"filename": "config/registry.json"}]
        bad = copy.deepcopy(self.registry)
        bad["repositories"]["example/repo"] = ["bad"]
        self.contents[("config/registry.json", C)] = json.dumps(bad)
        self.pulls[9]["changed_files"] = 1
        self.files[9] = [{"filename": "docs/knowledge/note.md"}]

    def test_scan_reads_rest_shaped_files_and_isolates_failures(self):
        reader = ScanAPI(self.pulls, self.files, self.contents, B, MB)
        result = self.gov.scan(reader)
        records = {record["key"]: record for record in self.gov.list()}
        first = records["example/repo#1"]
        self.assertEqual(first["phase"], "verifying")
        self.assertTrue(any("Scope change for d3-corp/corp-integrated-dashboard" in item
                            for item in first["criteria"]))
        self.assertEqual(len(records["example/repo#2"]["files"]), 150)
        self.assertEqual(records["example/repo#3"]["phase"], "ineligible")
        self.assertIn("contract_master/moved.py", records["example/repo#3"]["reason"])
        for number in (4, 5, 6):
            self.assertNotIn("example/repo#" + str(number), records)
        self.assertEqual(records["example/repo#7"]["phase"], "verifying")
        self.assertEqual(records["example/repo#8"]["phase"], "ineligible")
        self.assertEqual(records["example/repo#9"]["phase"], "verifying")
        retry = {item["number"] for item in result["records"] if item.get("retry")}
        self.assertEqual(retry, {4, 5, 6})

    def test_scan_refuses_without_checkout(self):
        gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease)
        with self.assertRaisesRegex(ContractError, "checkout"):
            gov.scan(ScanAPI(self.pulls, self.files, self.contents, B, MB))

    def test_scan_refuses_stale_checkout(self):
        self.gov.checkout = FakeCheckout(A)
        with self.assertRaisesRegex(ContractError, "not the base branch tip"):
            self.gov.scan(ScanAPI(self.pulls, self.files, self.contents, B, MB))

    def test_unreadable_pr_is_a_retry_and_records_nothing(self):
        self.pulls = {1: self.pulls[1], 2: self.pulls[2]}
        self.pulls[2] = dict(self.pulls[2], head=None)
        result = self.gov.scan(ScanAPI(self.pulls, self.files, self.contents, B, MB))
        retry = [item for item in result["records"] if item.get("retry")]
        self.assertEqual([(item["number"], item["error"]) for item in retry],
                         [(2, "GitHub PR reply is unreadable; preserve review state")])
        self.assertIsNone(self.gov.get("example/repo#2"))
        self.assertEqual(self.gov.get("example/repo#1")["phase"], "verifying")

    def test_scan_skips_closed_and_closed_ineligible_records(self):
        with self.store.transaction() as db:
            db.execute("INSERT OR REPLACE INTO pr_reviews VALUES(?,?)", (
                "example/repo#1", json.dumps({
                    "key": "example/repo#1", "repo": "example/repo", "number": 1,
                    "phase": "closed", "closed_at": 1.0, "history": [], "files": []})))
            db.execute("INSERT OR REPLACE INTO pr_reviews VALUES(?,?)", (
                "example/repo#2", json.dumps({
                    "key": "example/repo#2", "repo": "example/repo", "number": 2,
                    "phase": "ineligible", "closed_at": 1.0, "history": [], "files": []})))
        api = ScanAPI({}, {}, {}, B, MB)
        self.gov.scan(api)
        self.assertFalse(any("/pulls/1" in path or "/pulls/2" in path for path in api.calls))

    def test_scan_stops_reading_escalated_record_once_its_pr_is_closed(self):
        with self.store.transaction() as db:
            db.execute("INSERT OR REPLACE INTO pr_reviews VALUES(?,?)", (
                "example/repo#1", json.dumps({
                    "key": "example/repo#1", "repo": "example/repo", "number": 1,
                    "phase": "escalated", "closed_at": None, "closed_state": None,
                    "base_sha": A, "head_sha": A,
                    "history": [{"head_sha": A, "base_sha": A, "at": 1.0}], "files": []})))
        self.pulls[1].update(state="closed", merged=True, merged_at="2026-11-25T00:00:00Z")
        api = ScanAPI({1: self.pulls[1]}, self.files, self.contents, B, MB)
        self.gov.scan(api)
        record = self.gov.get("example/repo#1")
        self.assertEqual(record["phase"], "escalated")
        self.assertEqual(record["closed_state"], "merged")
        self.assertEqual(record["history"], [{"head_sha": A, "base_sha": A, "at": 1.0}])
        self.assertEqual(record["base_sha"], A)
        api.calls.clear()
        self.gov.scan(api)
        self.assertFalse(any("/pulls/1" in path for path in api.calls))

    def test_scan_ignores_closed_pulls_without_records(self):
        self.pulls[1].update(state="closed", merged=True,
                             merged_at="2026-11-01T00:00:00Z")
        api = ScanAPI(self.pulls, self.files, self.contents, B, MB)
        self.gov.scan(api)
        self.assertIsNone(self.gov.get("example/repo#1"))

    def test_reopened_closed_pr_is_reevaluated(self):
        self.pulls[1]["changed_files"] = 2
        self.files[1] = [{"filename": "config/registry.json"},
                         {"filename": "docs/onboarding/repositories.md"}]
        reader = ScanAPI(self.pulls, self.files, self.contents, B, MB)
        self.gov.scan(reader)
        self.assertEqual(self.gov.get("example/repo#1")["phase"], "verifying")
        self.pulls[1].update(state="closed", merged=True, merged_at="2026-11-01T00:00:00Z")
        self.gov.scan(reader)
        self.assertEqual(self.gov.get("example/repo#1")["phase"], "closed")
        self.pulls[1].update(state="open", merged=False, merged_at=None)
        self.gov.scan(reader)
        self.assertEqual(self.gov.get("example/repo#1")["phase"], "verifying")


class GapTests(GovernanceFixture):
    def setUp(self):
        super().setUp()
        self.head = "1" * 40
        self.gov.checkout = FakeCheckout(self.head)
        self.c1, self.c2, self.c3, self.c4 = ("2" * 40, "3" * 40, "4" * 40, "5" * 40)
        self.commits = [
            {"sha": self.c4, "parents": [{"sha": self.c3}]},
            {"sha": self.c3, "parents": [{"sha": self.c2}]},
            {"sha": self.c2, "parents": [{"sha": self.c1}]},
            {"sha": self.c1, "parents": [{"sha": self.head}]},
        ]
        self.pulls = {
            self.c2: [{"number": 7, "html_url": "https://github.com/example/repo/pull/7",
                       "user": {"login": "person"}, "merged_at": "2026-11-01T00:00:00Z", "state": "closed",
                       "head": {"sha": "6" * 40}, "base": {"ref": "main"}}],
            self.c1: [],
        }
        with self.store.transaction() as db:
            db.execute("INSERT INTO pr_reviews VALUES(?,?)", (
                "example/repo#10", json.dumps({
                    "key": "example/repo#10", "number": 10, "phase": "merged",
                    "merge_receipt": {"merged_commit": self.c4}})))
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?)", (
                "t1", "D3S-1", "r", 0, json.dumps({
                    "id": "t1", "phase": "done",
                    "merge_receipt": {"merged_commit": self.c3}})))

    def gaps(self, api):
        return self.gov.gaps(api)

    def test_gaps_refuses_without_checkout(self):
        gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease)
        with self.assertRaisesRegex(ContractError, "checkout"):
            gov.gaps(GapAPI(self.head, self.head, [], {}))

    def stored(self, repo):
        with self.store.transaction(write=False) as db:
            row = db.execute("SELECT data FROM scan_state WHERE repo=?", (repo,)).fetchone()
        return json.loads(row[0]) if row else None

    def test_classifies_governance_task_human_and_direct_commits(self):
        api = GapAPI(self.head, self.c4, self.commits, self.pulls,
                     files=[{"filename": "config/registry.json"}])
        status = self.gaps(api)["gaps"][0]
        self.assertFalse(status["current"])
        self.assertEqual(status["ahead_by"], 4)
        self.assertEqual(status["commits"], 4)
        self.assertEqual(status["governance_merges"], 1)
        self.assertEqual(status["task_merges"], 1)
        self.assertEqual(status["human_merges"][0]["number"], 7)
        self.assertFalse(status["human_merges"][0]["recorded"])
        self.assertEqual(status["direct_pushes"], [self.c1])
        self.assertTrue(status["registry_changed"])
        self.assertFalse(status["truncated"], status)
        self.assertEqual(self.stored("example/repo")["human_merges"][0]["number"], 7)

    def test_current_checkout_records_no_gap(self):
        api = GapAPI(self.head, self.head, [], {})
        status = self.gaps(api)["gaps"][0]
        self.assertTrue(status["current"])
        self.assertEqual(status["tip"], self.head)
        self.assertTrue(self.stored("example/repo")["current"])

    def test_provider_error_is_recorded_not_raised(self):
        api = GapAPI(self.head, self.c4, self.commits, self.pulls, error="boom")
        status = self.gaps(api)["gaps"][0]
        self.assertFalse(status["current"])
        self.assertIn("boom", status["error"])
        self.assertEqual(self.stored("example/repo")["error"], status["error"])

    def test_missing_parent_marks_the_gap_truncated(self):
        api = GapAPI(self.head, self.c4, [self.commits[0]], {})
        status = self.gaps(api)["gaps"][0]
        self.assertTrue(status["truncated"])
        self.assertEqual(status["commits"], 1)

    def test_file_cap_marks_registry_unknown_and_truncated(self):
        api = GapAPI(self.head, self.c4, self.commits, self.pulls,
                     files=[{"filename": "docs/%d" % index} for index in range(300)])
        status = self.gaps(api)["gaps"][0]
        self.assertIsNone(status["registry_changed"])
        self.assertTrue(status["truncated"])

    def test_missing_file_list_is_unknown(self):
        api = GapAPI(self.head, self.c4, self.commits, self.pulls, files=None)
        status = self.gaps(api)["gaps"][0]
        self.assertIsNone(status["registry_changed"])
        self.assertTrue(status["truncated"])

    def test_non_string_merged_commit_does_not_disable_the_gauge(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO pr_reviews VALUES(?,?)", (
                "example/repo#11", json.dumps({
                    "key": "example/repo#11", "number": 11, "phase": "merged",
                    "merge_receipt": {"merged_commit": [123]}})))
        api = GapAPI(self.head, self.c4, self.commits, self.pulls,
                     files=[{"filename": "config/registry.json"}])
        status = self.gaps(api)["gaps"][0]
        self.assertEqual(status["governance_merges"], 1)
        self.assertFalse(status["truncated"])

    def test_disabled_repo_rows_are_removed(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO scan_state(repo,data) VALUES(?,?)",
                       ("other/repo", json.dumps({"repo": "other/repo", "error": "old"})))
        api = GapAPI(self.head, self.head, [], {})
        self.gaps(api)
        self.assertIsNone(self.stored("other/repo"))
        self.assertTrue(self.stored("example/repo")["current"])

    def test_an_open_pr_association_is_a_direct_push(self):
        pulls = dict(self.pulls)
        pulls[self.c2] = [{"number": 7, "html_url": "u", "user": {"login": "person"}, "state": "open",
                           "head": {"sha": self.c2}, "base": {"ref": "main"}, "merged_at": None, "merged": False}]
        api = GapAPI(self.head, self.c4, self.commits, pulls,
                     files=[{"filename": "config/registry.json"}])
        status = self.gaps(api)["gaps"][0]
        self.assertEqual(status["human_merges"], [])
        self.assertIn(self.c2, status["direct_pushes"])

    def test_merge_commit_follows_the_first_parent(self):
        commits = copy.deepcopy(self.commits)
        commits[0]["parents"] = [{"sha": self.c3}, {"sha": "9" * 40}]
        api = GapAPI(self.head, self.c4, commits, self.pulls,
                     files=[{"filename": "config/registry.json"}])
        status = self.gaps(api)["gaps"][0]
        self.assertEqual(status["commits"], 4)
        self.assertEqual(status["direct_pushes"], [self.c1])

    def test_malformed_block_replaces_a_stale_current_row(self):
        with self.store.transaction() as db:
            db.execute("INSERT OR REPLACE INTO scan_state(repo,data) VALUES(?,?)",
                       ("example/repo", json.dumps({"repo": "example/repo", "current": True})))
        broken = copy.deepcopy(self.registry)
        broken["repositories"]["example/repo"]["governance_review"] = {"enabled": True}
        reader = GapAPI(self.head, self.head, [], {})
        gov = governance.Governance(self.store, broken, self.clock, lease=self.lease,
                                    checkout=FakeCheckout(self.head))
        result = gov.gaps(reader)
        self.assertIn("error", result["gaps"][0])
        stored = self.stored("example/repo")
        self.assertFalse(stored["current"])
        self.assertIn("error", stored)

    def test_each_enabled_repository_gets_a_row(self):
        registry = copy.deepcopy(self.registry)
        registry["repositories"]["example/other"] = copy.deepcopy(
            registry["repositories"]["example/repo"])
        registry["repositories"]["example/other"]["url"] = "https://github.com/example/other"
        api = GapAPI(self.head, self.head, [], {})
        gov = governance.Governance(self.store, registry, self.clock, lease=self.lease,
                                    checkout=FakeCheckout(self.head))
        result = gov.gaps(api)
        self.assertEqual([item["repo"] for item in result["gaps"]],
                         ["example/repo", "example/other"])
        self.assertTrue(self.stored("example/other")["current"])


class RefreshTests(GovernanceFixture):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.origin = Path(temp.name) / "origin.git"
        self.clone = Path(temp.name) / "clone"
        subprocess.run(["git", "init", "--bare", "-q", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True,
                       stderr=subprocess.DEVNULL)
        self.git(self.clone, "config", "user.email", "test@example.invalid")
        self.git(self.clone, "config", "user.name", "Test")
        self.git(self.clone, "checkout", "-q", "-b", "main")
        (self.clone / "config").mkdir()
        (self.clone / "config/registry.json").write_text(json.dumps(self.registry) + "\n")
        (self.clone / "a.txt").write_text("base\n")
        self.git(self.clone, "add", "a.txt", "config/registry.json")
        self.git(self.clone, "commit", "-qm", "base")
        self.base = self.git(self.clone, "rev-parse", "HEAD").strip()
        self.git(self.clone, "push", "-q", "origin", "main")
        self.gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease,
                                         checkout=governance.Checkout(self.clone))

    def git(self, root, *args):
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                              text=True).stdout

    def record(self, merged):
        with self.store.transaction() as db:
            db.execute("INSERT OR REPLACE INTO pr_reviews VALUES(?,?)", (KEY, json.dumps({
                "key": KEY, "phase": "merged", "merge_receipt": {"merged_commit": merged},
                "merge_steps": {}, "head_sha": merged})))

    def advance_remote(self, name, content="next\n"):
        (self.clone / name).write_text(content)
        self.git(self.clone, "add", name)
        self.git(self.clone, "commit", "-qm", name)
        commit = self.git(self.clone, "rev-parse", "HEAD").strip()
        self.git(self.clone, "push", "-q", "origin", "main")
        self.git(self.clone, "reset", "-q", "--hard", self.base)
        return commit

    def test_fast_forwards_to_recorded_merge(self):
        commit = self.advance_remote("merged.txt")
        self.record(commit)
        (self.clone / "untracked.txt").write_text("keep\n")
        result = self.gov.refresh()
        self.assertEqual(result, {"refreshed": True, "commit": commit})
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD").strip(), commit)
        self.assertTrue((self.clone / "untracked.txt").exists())

    def test_fast_forward_reloads_registry(self):
        updated = {**self.registry, "marker": "after refresh"}
        commit = self.advance_remote("config/registry.json", json.dumps(updated) + "\n")
        self.record(commit)
        result = self.gov.refresh()
        self.assertEqual(result, {"refreshed": True, "commit": commit})
        self.assertEqual(self.gov.registry.get("marker"), "after refresh")

    def test_no_op_when_base_is_current(self):
        result = self.gov.refresh()
        self.assertEqual(result, {"refreshed": False})

    def test_no_op_when_no_governance_repo_enabled(self):
        self.registry["repositories"]["example/repo"]["governance_review"]["enabled"] = False
        self.assertEqual(self.gov.refresh(), {"refreshed": False})

    def test_refuses_without_checkout(self):
        gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease)
        with self.assertRaisesRegex(ContractError, "checkout"):
            gov.refresh()
        disabled = copy.deepcopy(self.registry)
        disabled["repositories"]["example/repo"]["governance_review"]["enabled"] = False
        gov_disabled = governance.Governance(self.store, disabled, self.clock, lease=self.lease)
        with self.assertRaisesRegex(ContractError, "checkout"):
            gov_disabled.refresh()

    def test_refuses_foreign_registry_path(self):
        foreign = self.clone / "other.json"
        disabled = copy.deepcopy(self.registry)
        disabled["repositories"]["example/repo"]["governance_review"]["enabled"] = False
        foreign.write_text(json.dumps(disabled) + "\n")
        gov = governance.Governance(self.store, disabled, self.clock, lease=self.lease,
                                    checkout=governance.Checkout(self.clone, foreign))
        with self.assertRaisesRegex(ContractError, "config/registry.json"):
            gov.refresh()

    def test_refuses_unrecorded_remote_commit(self):
        self.advance_remote("unrecorded.txt")
        with self.assertRaises(ContractError) as caught:
            self.gov.refresh()
        self.assertIn("outside the governance path", str(caught.exception))
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD").strip(), self.base)

    def test_refuses_dirty_tracked_file(self):
        (self.clone / "a.txt").write_text("dirty\n")
        with self.assertRaises(ContractError):
            self.gov.refresh()
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD").strip(), self.base)

    def test_refuses_wrong_branch(self):
        self.git(self.clone, "checkout", "-q", "-b", "topic")
        with self.assertRaisesRegex(ContractError, "governance base branch"):
            self.gov.refresh()


class BindingTests(GovernanceFixture):
    def test_head_move_before_verify_resets(self):
        record = self.verified("changes")
        self.assertEqual(record["changes_verdicts"], 1)
        moved = self.intake(pull=pull(head=C))
        self.assertEqual(moved["phase"], "verifying")
        self.assertEqual(moved["head_sha"], C)
        self.assertEqual(len(moved["history"]), 2)
        self.assertEqual(moved["changes_verdicts"], 1)

    def test_head_move_after_verify_resets(self):
        self.verified()
        moved = self.intake(pull=pull(head=C))
        self.assertEqual(moved["phase"], "verifying")
        self.assertIsNone(moved["verification"])
        self.assertEqual(moved["merge_steps"], {})

    def test_head_move_between_approve_and_merge_resets_without_merge_write(self):
        self.verified()
        app = self.app()
        app.fail["merge"] = ProviderError("connection reset")
        with self.assertRaises(ProviderError):
            self.merge(app)
        self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)
        app.pulls[1]["head"]["sha"] = C
        before = list(app.writes)
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(app.writes, before)
        self.assertEqual([write for write in app.writes if write[0] == "merge"], [])
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "verifying")
        self.assertIsNone(record["verification"])

    def test_base_move_resets_without_writes(self):
        self.verified()
        app = self.app()
        with self.assertRaises(ContractError):
            self.merge(app, base=C, checkout=C)
        self.assertEqual(app.writes, [])
        self.assertEqual(self.gov.get(KEY)["phase"], "verifying")

    def test_second_coordinator_cannot_write(self):
        for case in ("different", "expired", "missing"):
            with self.subTest(case=case):
                self.setUp()
                record = self.intake()
                if case == "different":
                    with self.assertRaises(ContractError):
                        self.gov = governance.Governance(self.store, self.registry, self.clock, lease="bogus")
                        self.intake()
                elif case == "expired":
                    self.clock.now += 81 * 60
                    with self.assertRaises(ContractError):
                        self.intake()
                else:
                    with self.store.transaction() as db:
                        db.execute("DELETE FROM turn_lease")
                    with self.assertRaises(ContractError):
                        self.intake()
                self.assertEqual(self.gov.get(record["key"]), record)


class LeaseFenceTests(GovernanceFixture):
    """The store checks the lease on every governance write (docs/plans/governance-record-fence.md)."""

    def test_without_a_lease_it_reads_but_cannot_write(self):
        record = self.intake()
        reader = governance.Governance(self.store, self.registry, self.clock)
        self.assertEqual(reader.get(KEY), record)
        self.assertEqual(reader.list(), [record])
        with self.assertRaisesRegex(ContractError, "lease"):
            reader.withdraw(KEY, record["head_sha"], "no lease")
        self.assertEqual(self.gov.get(KEY), record)

    def test_any_write_transaction_is_fenced_without_its_own_check(self):
        self.intake()
        reader = governance.Governance(self.store, self.registry, self.clock)
        with self.assertRaisesRegex(ContractError, "lease"):
            with reader.store.transaction() as db:
                db.execute("DELETE FROM pr_reviews")
        self.assertEqual(len(self.gov.list()), 1)

    def test_the_callers_store_stays_unfenced(self):
        # preflight ends its lease through this store, even when the lease has expired.
        self.assertIsNone(self.store.authorize)
        self.clock.now += 81 * 60
        self.assertEqual(TurnLease(self.store, self.clock).end(self.lease), {"released": True})

    def test_reads_do_not_wait_for_a_writer(self):
        record = self.intake()
        with self.store.transaction():
            self.assertEqual(self.gov.get(KEY), record)
            self.assertEqual(self.gov.list(), [record])


class PhaseChangeTests(GovernanceFixture):
    """Phase changes of a governance record (docs/plans/governance-record-fence.md)."""

    def owner_merge(self):
        return self.intake(pull=dict(copy.deepcopy(self.pull), labels=[{"name": "owner-merge"}]))

    def test_an_open_review_becomes_ineligible_when_the_owner_takes_the_pr(self):
        self.assertEqual(self.intake()["phase"], "verifying")
        self.assertEqual(self.owner_merge()["phase"], "ineligible")

    def test_a_review_with_requested_changes_becomes_ineligible_when_the_owner_takes_the_pr(self):
        self.assertEqual(self.verified("changes")["phase"], "changes_requested")
        self.assertEqual(self.owner_merge()["phase"], "ineligible")

    def test_a_pass_after_requested_changes_awaits_merge(self):
        record = self.verified("changes")
        self.assertEqual(self.gov.verify(KEY, self.evidence(record))["phase"], "awaiting_merge")

    def test_an_illegal_change_is_refused_and_saves_nothing(self):
        def escalated():
            self.verified("changes")
            return self.gov.verify(KEY, dict(self.evidence(self.gov.get(KEY), "changes"),
                                             corrections=["Still wrong"]))

        def merged():
            self.verified()
            return self.merge(self.app())

        for phase, reach in (("escalated", escalated), ("merged", merged)):
            with self.subTest(phase=phase):
                self.setUp()
                record = reach()
                self.assertEqual(record["phase"], phase)
                with self.assertRaisesRegex(ContractError, "Illegal governance phase change: " + phase):
                    self.gov.withdraw(KEY, record["head_sha"], "too late")
                self.assertEqual(self.gov.get(KEY), record)

    def test_a_reopened_pr_can_be_ineligible(self):
        self.intake()
        self.assertEqual(self.intake(pull=dict(copy.deepcopy(self.pull), state="closed"))["phase"], "closed")
        self.assertEqual(self.owner_merge()["phase"], "ineligible")


class VerifyAndMergeTests(GovernanceFixture):
    def test_unreadable_pr_keeps_the_verification_and_writes_nothing(self):
        for broken in ({"head": None}, {"base": None}):
            with self.subTest(broken=broken):
                self.setUp()
                self.verified()
                app = self.app()
                app.pulls[1].update(broken)
                with self.assertRaisesRegex(ProviderError, "unreadable"):
                    self.merge(app)
                record = self.gov.get(KEY)
                self.assertEqual(record["phase"], "awaiting_merge")
                self.assertEqual(record["verification"]["verdict"], "pass")
                self.assertEqual(app.writes, [])

    def test_verify_rejects_stale_head_missing_criterion_and_wrong_commit(self):
        record = self.intake()
        good = self.evidence(record)
        with self.assertRaises(ContractError):
            self.gov.verify(KEY, dict(good, head_sha=C))
        missing = copy.deepcopy(good)
        missing["acceptance_evidence"] = missing["acceptance_evidence"][1:]
        with self.assertRaises(ContractError):
            self.gov.verify(KEY, missing)
        wrong = copy.deepcopy(good)
        wrong["checks"][0]["commit"] = C
        with self.assertRaises(ContractError):
            self.gov.verify(KEY, wrong)
        self.assertEqual(self.gov.get(KEY)["phase"], "verifying")

    def test_second_changes_verdict_escalates(self):
        record = self.verified("changes")
        self.assertEqual(record["phase"], "changes_requested")
        self.assertEqual(record["changes_verdicts"], 1)
        second = self.evidence(record, "changes")
        second["corrections"] = ["Also correct the onboarding example"]
        record = self.gov.verify(KEY, second)
        self.assertEqual(record["phase"], "escalated")
        self.assertEqual(record["changes_verdicts"], 2)

    def test_replayed_verification_does_not_consume_another_verdict(self):
        for verdict in ("pass", "changes"):
            with self.subTest(verdict=verdict):
                self.setUp()
                record = self.intake()
                report = self.evidence(record, verdict)
                accepted = self.gov.verify(KEY, report)
                replayed = self.gov.verify(KEY, copy.deepcopy(report))
                self.assertEqual(replayed, accepted)
                self.assertEqual(self.gov.get(KEY), accepted)

    def test_retargeted_pr_invalidates_verification_without_provider_writes(self):
        self.verified()
        app = self.app()
        app.pulls[1]["base"]["ref"] = "release"
        with self.assertRaisesRegex(ContractError, "^PR target branch moved"):
            self.merge(app)
        self.assertEqual(app.writes, [])
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "verifying")
        self.assertIsNone(record["verification"])

    def test_retarget_during_check_read_stops_before_provider_writes(self):
        self.verified()
        app = self.app()
        original = app.get

        def retarget(path):
            if "/check-runs" in path:
                app.pulls[1]["base"]["ref"] = "release"
            return original(path)

        app.get = retarget
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(app.writes, [])
        self.assertIsNone(self.gov.get(KEY)["verification"])

    def test_base_advancing_after_initial_read_prevents_merge(self):
        self.verified()
        app = self.app()
        app.pulls[1]["base"]["sha"] = B
        original = app.approve

        def approve(number, commit, body):
            original(number, commit, body)
            app.pulls[number]["base"]["sha"] = C

        app.approve = approve
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)
        self.assertEqual([write for write in app.writes if write[0] == "merge"], [])
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "verifying")
        self.assertIsNone(record["verification"])
        self.assertEqual(record["merge_steps"], {})

    def test_crash_points_rerun_without_duplicate_writes(self):
        for point in ("create_check", "approve", "merge"):
            with self.subTest(point=point):
                self.setUp()
                self.verified()
                app = self.app()
                app.fail[point] = ProviderError("connection reset")
                with self.assertRaises(ProviderError):
                    self.merge(app)
                self.merge(app)
                self.assertEqual(len([write for write in app.writes if write[0] == "check"]), 1)
                self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)
                self.assertEqual(len([write for write in app.writes if write[0] == "merge"]), 1)

    def test_merge_confirm_failure_recovers_after_base_advance(self):
        self.verified()
        app = self.app()

        failed = []

        def reader(path):
            if "/pulls/" in path and not failed:
                failed.append(path)
                raise ProviderError("lost acknowledgement")
            return app.get(path)

        with self.assertRaises(ProviderError):
            self.gov.merge(KEY, app, reader)
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")
        self.assertEqual(len([write for write in app.writes if write[0] == "check"]), 1)
        self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)
        self.assertEqual(len([write for write in app.writes if write[0] == "merge"]), 1)
        unchanged = self.intake(pull=pull(state="closed", merged=True,
                                         merged_at="2026-11-01T00:00:00Z"))
        self.assertEqual(unchanged["phase"], "awaiting_merge")
        # Checkout HEAD is still B while remote base_tip advanced to C: recovery still succeeds.
        merged = self.gov.merge(KEY, app, reader)
        self.assertEqual(merged["phase"], "merged")
        self.assertIsNotNone(merged["merge_receipt"])
        self.assertEqual(len([write for write in app.writes if write[0] == "check"]), 1)
        self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)
        self.assertEqual(len([write for write in app.writes if write[0] == "merge"]), 1)

    def test_crash_after_merge_before_merged_step_recovers(self):
        self.verified()
        clock = self.clock

        class ClockJumpApp(FakeApp):
            def merge(self, number, commit, method="squash"):
                super().merge(number, commit, method)
                clock.now += 81 * 60

        app = ClockJumpApp(login="codex-bot[bot]", app_id=7)
        app.pulls[1] = copy.deepcopy(self.pull)
        with self.assertRaises(ContractError):
            self.gov.merge(KEY, app, app.get)
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")
        self.assertEqual(len([write for write in app.writes if write[0] == "merge"]), 1)
        TurnLease(self.store, self.clock).renew(self.lease, 60)
        # Checkout HEAD is still B while remote base_tip is now C: recovery reads back without writes.
        merged = self.gov.merge(KEY, app, app.get)
        self.assertEqual(merged["phase"], "merged")
        self.assertEqual(len([write for write in app.writes if write[0] == "check"]), 1)
        self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)
        self.assertEqual(len([write for write in app.writes if write[0] == "merge"]), 1)

    def test_stale_checkout_refuses_without_opening_app_or_writing(self):
        self.verified()
        app = self.app()
        app.base_tip = C
        opened = []
        with self.assertRaisesRegex(ContractError, "review-refresh"):
            self.gov.merge(KEY, lambda repo: opened.append(repo) or app, app.get)
        self.assertEqual(opened, [])
        self.assertEqual(app.writes, [])

    def test_stale_checkout_with_changed_policy_does_not_withdraw_record(self):
        self.verified()
        self.registry["repositories"]["example/repo"]["governance_review"]["checks"].append("other")
        app = self.app()
        app.base_tip = C
        with self.assertRaisesRegex(ContractError, "review-refresh"):
            self.gov.merge(KEY, app, app.get)
        self.assertEqual(app.writes, [])
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def test_stale_checkout_after_failed_merge_attempt_refuses_without_writes(self):
        self.verified()
        self.gov._intent(KEY, A, "merge")
        app = self.app()
        app.base_tip = C
        with self.assertRaisesRegex(ContractError, "review-refresh.*no merge to recover"):
            self.gov.merge(KEY, app, app.get)
        self.assertEqual(app.writes, [])
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def test_unclean_checkout_after_merge_attempt_still_refuses(self):
        self.verified()
        self.gov._intent(KEY, A, "merge")
        self.gov.checkout = FakeCheckout(error=ContractError("review-merge requires a clean checkout"))
        app = self.app()
        app.merge(1, A)
        app.review_list.append({"user": {"login": app.login, "type": "Bot"}, "state": "APPROVED", "commit_id": A})
        with self.assertRaisesRegex(ContractError, "clean checkout"):
            self.gov.merge(KEY, app, app.get)
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def test_merge_refuses_without_checkout(self):
        self.verified()
        gov = governance.Governance(self.store, self.registry, self.clock, lease=self.lease)
        with self.assertRaisesRegex(ContractError, "checkout"):
            gov.merge(KEY, self.app(), self.app().get)

    def test_merge_refuses_closed_activation_gates_before_opening_app(self):
        self.verified()
        opened = []
        for field, target in (("automation_enabled", None), ("merge_gate_audited", "example/repo")):
            with self.subTest(field=field):
                reg = copy.deepcopy(self.registry)
                if target:
                    reg["repositories"][target][field] = False
                else:
                    reg[field] = False
                gov = governance.Governance(self.store, reg, self.clock, lease=self.lease,
                                            checkout=FakeCheckout(B))
                with self.assertRaisesRegex(ContractError, "not enabled"):
                    gov.merge(KEY, lambda repo: opened.append(repo), self.app().get)
        self.assertEqual(opened, [])

    def test_merged_at_different_head_escalates(self):
        self.verified()
        app = self.app()
        app.pulls[1].update(state="closed", merged=True, merged_at="2026-11-01T00:00:00Z")
        app.pulls[1]["head"]["sha"] = C
        with self.assertRaises(ContractError) as caught:
            self.merge(app)
        self.assertIn("not verified", str(caught.exception))
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "escalated")
        self.assertEqual(record["reason"], "PR merged at a head that was not verified")
        self.assertEqual(app.writes, [])

    def test_409_head_move_resets_and_does_not_retry_merge(self):
        self.verified()

        class RacingApp(FakeApp):
            def __init__(self):
                super().__init__(login="codex-bot[bot]", app_id=7)
                self.merge_calls = 0

            def merge(self, number, commit, method="squash"):
                self.merge_calls += 1
                self.pulls[number]["head"]["sha"] = C
                raise github_app.GitHubWriteError(409, "head moved")

        app = RacingApp()
        app.pulls[1] = copy.deepcopy(self.pull)
        with self.assertRaises(ContractError) as caught:
            self.merge(app)
        self.assertIn("head moved", str(caught.exception))
        self.assertEqual(app.merge_calls, 1)
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "verifying")
        self.assertIsNone(record["verification"])
        self.assertEqual(record["merge_steps"], {})

    def test_409_conflict_without_head_move_escalates(self):
        self.verified()

        class ConflictApp(FakeApp):
            def merge(self, number, commit, method="squash"):
                self.pulls[number]["mergeable_state"] = "dirty"
                raise github_app.GitHubWriteError(409, "conflict")

        app = ConflictApp(login="codex-bot[bot]", app_id=7)
        app.pulls[1] = copy.deepcopy(self.pull)
        with self.assertRaises(ContractError) as caught:
            self.waiting_merge(app)
        self.assertIn("escalate", str(caught.exception))
        self.assertEqual(self.gov.get(KEY)["phase"], "escalated")

    def test_check_race_405_merges_without_escalation(self):
        self.verified()
        app = self.app()
        app.fail["merge"] = github_app.GitHubWriteError(
            405, "Required status check \"codex-verification\" is expected.")
        record = self.waiting_merge(app)
        self.assertEqual(record["phase"], "merged")
        self.assertEqual(len([write for write in app.writes if write[0] == "merge"]), 1)

    def test_failed_required_check_escalates(self):
        self.verified()
        app = self.app()
        app.pulls[1]["mergeable_state"] = "blocked"
        app.required = ["tests"]
        app.runs.append({"id": 90, "name": "tests", "head_sha": A, "status": "completed",
                         "conclusion": "failure", "app": {"id": 1}})
        with self.assertRaises(ContractError):
            self.waiting_merge(app)
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "escalated")
        self.assertEqual(record["reason"], "Required check failed: tests")
        self.assertEqual([write for write in app.writes if write[0] == "merge"], [])

    def test_pending_check_waits_without_escalating(self):
        self.verified()
        app = self.app()
        app.pulls[1]["mergeable_state"] = "blocked"
        app.statuses.append({"context": "ci/legacy", "state": "pending", "sha": A})
        result = self.waiting_merge(app)
        self.assertTrue(result["waiting"])
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "awaiting_merge")
        self.assertEqual(record["merge_steps"]["waiting"], result["reason"])
        app.pulls[1]["mergeable_state"] = "clean"
        record = self.waiting_merge(app)
        self.assertEqual(record["phase"], "merged")
        self.assertNotIn("waiting", record["merge_steps"])
        self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)

    def test_refusal_then_head_move_resets_instead_of_escalating(self):
        self.verified()
        app = self.app()
        calls = []

        def refuse(number, commit, method="squash"):
            calls.append(commit)
            if len(calls) == 2:
                app.pulls[1]["head"]["sha"] = C
                raise github_app.GitHubWriteError(409, "Head branch was modified")
            raise github_app.GitHubWriteError(405, "Required status check is expected")

        app.merge = refuse
        with self.assertRaises(ContractError):
            self.waiting_merge(app)
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "verifying")
        self.assertIsNone(record["verification"])

    def test_base_move_during_wait_resets(self):
        self.verified()
        app = self.app()
        app.pulls[1]["base"]["sha"] = B
        app.pulls[1]["mergeable_state"] = "blocked"

        def move(count):
            if count == 1:
                app.pulls[1]["base"]["sha"] = C

        with self.assertRaises(ContractError):
            self.waiting_merge(app, on_sleep=move)
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "verifying")
        self.assertIsNone(record["verification"])
        self.assertEqual([write for write in app.writes if write[0] == "merge"], [])

    def test_lease_expiry_inside_github_reads_prevents_all_mutations(self):
        for trigger in ("pull", "reviews", "check_runs"):
            with self.subTest(trigger=trigger):
                self.setUp()
                self.verified()
                clock = self.clock

                class JumpingApp(FakeApp):
                    def __init__(self):
                        super().__init__(login="codex-bot[bot]", app_id=7)

                    def _jump(self, name):
                        if name == trigger:
                            clock.now += 81 * 60

                    def get(self, path):
                        route = path.split("?", 1)[0]
                        self._jump("reviews" if route.endswith("/reviews") else
                                   "check_runs" if route.endswith("/check-runs") else
                                   "pull" if "/pulls/" in route else None)
                        return super().get(path)

                app = JumpingApp()
                app.pulls[1] = copy.deepcopy(self.pull)
                with self.assertRaises(ContractError):
                    self.merge(app)
                self.assertEqual(app.writes, [])

    def test_lease_takeover_between_approve_and_merge_prevents_merge(self):
        self.verified()
        store, clock = self.store, self.clock
        original = self.gov._step

        def takeover(key, head, step, value):
            original(key, head, step, value)
            if step == "approved":
                with store.transaction() as db:
                    db.execute("INSERT OR REPLACE INTO turn_lease VALUES(1,?,?)",
                               ("other", clock.now + 3600))

        self.gov._step = takeover
        app = self.app()
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(len([write for write in app.writes if write[0] == "approve"]), 1)
        self.assertEqual([write for write in app.writes if write[0] == "merge"], [])
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def test_second_changes_verdict_after_head_move_escalates(self):
        record = self.verified("changes")
        self.assertEqual(record["changes_verdicts"], 1)
        moved = self.intake(pull=pull(head=C))
        self.assertEqual(moved["phase"], "verifying")
        self.assertEqual(moved["changes_verdicts"], 1)
        record = self.gov.verify(KEY, self.evidence(moved, "changes"))
        self.assertEqual(record["phase"], "escalated")
        self.assertEqual(record["changes_verdicts"], 2)

    def test_escalation_is_sticky_and_blocks_verify_and_merge(self):
        record = self.verified("changes")
        moved = self.intake(pull=pull(head=C))
        record = self.gov.verify(KEY, self.evidence(moved, "changes"))
        self.assertEqual(record["phase"], "escalated")
        later = self.intake(pull=pull(head="e" * 40))
        self.assertEqual(later["phase"], "escalated")
        self.assertEqual(later["changes_verdicts"], 2)
        self.assertEqual(later["head_sha"], C)
        self.assertEqual(later["verification"], record["verification"])
        self.assertEqual(later["merge_steps"], record["merge_steps"])
        evidence = self.evidence(later, "pass")
        evidence["head_sha"] = "e" * 40
        with self.assertRaises(ContractError):
            self.gov.verify(KEY, evidence)
        app = self.app()
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(app.writes, [])

    def test_human_veto_escalation_stays_escalated(self):
        self.verified()
        app = self.app()
        app.review_list.append({"user": {"login": "person", "type": "User"},
                                "state": "CHANGES_REQUESTED", "commit_id": A})
        with self.assertRaises(ContractError):
            self.merge(app)
        later = self.intake(pull=pull(head=C))
        self.assertEqual(later["phase"], "escalated")
        self.assertEqual(later["reason"], "A human requested changes")

    def test_human_veto_escalates_without_writes(self):
        self.verified()
        app = self.app()
        app.review_list.append({"user": {"login": "person", "type": "User"},
                                "state": "CHANGES_REQUESTED", "commit_id": A})
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(app.writes, [])
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "escalated")
        self.assertIn("human", record["reason"])

    def test_wrong_app_and_unmergeable_pr(self):
        self.verified()
        app = self.app()
        app.login = "other-bot[bot]"
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(app.writes, [])
        app = self.app()
        app.pulls[1]["mergeable_state"] = "dirty"
        with self.assertRaises(ContractError) as caught:
            self.merge(app)
        self.assertIn("escalate", str(caught.exception))
        self.assertEqual(self.gov.get(KEY)["phase"], "escalated")
        self.assertEqual([write for write in app.writes if write[0] == "merge"], [])

    def test_confirm_path_to_done(self):
        record = self.verified()
        merged = self.merge(self.app())
        self.assertEqual(merged["phase"], "merged")
        receipt = merged["merge_receipt"]
        evidence = {
            "version": "1.0", "key": KEY, "author": "claude",
            "accepted_commit": record["head_sha"], "merged_commit": receipt["merged_commit"],
            "merger": receipt["merger"],
            "correspondence_evidence": "Merged tree matches the reviewed head",
            "acceptance_evidence": ["Acceptance reconfirmed on the merged commit"],
            "checks": [{"id": check_id, "commit": receipt["merged_commit"], "passed": True,
                        "evidence": "independent check output"} for check_id in record["checks"]],
        }
        bad = dict(evidence, merger="someone-else")
        with self.assertRaises(ContractError):
            self.gov.confirm(KEY, bad)
        done = self.gov.confirm(KEY, evidence)
        self.assertEqual(done["phase"], "done")
        self.assertEqual(done["completion"], evidence)

    def test_merge_dry_run_writes_nothing_and_live_refuses_closed_gates(self):
        record = self.verified()
        arguments = argparse.Namespace(command="review-merge", key=KEY, lease=self.lease, live=False)
        result = review_merge(self.gov, arguments)
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["phase"], "awaiting_merge")
        self.assertEqual(result["head_sha"], record["head_sha"])
        self.assertEqual(result["blockers"], [])
        self.assertEqual(self.gov.get(KEY)["merge_steps"], {})
        arguments.live = True
        closed = copy.deepcopy(self.registry)
        closed["automation_enabled"] = False
        with self.assertRaises(ContractError):
            review_merge(governance.Governance(self.store, closed, self.clock, lease=self.lease,
                                               checkout=FakeCheckout(B)), arguments)
        unaudited = copy.deepcopy(self.registry)
        unaudited["repositories"]["example/repo"]["merge_gate_audited"] = False
        with self.assertRaises(ContractError):
            review_merge(governance.Governance(self.store, unaudited, self.clock, lease=self.lease,
                                               checkout=FakeCheckout(B)), arguments)


class PolicyRefusalTests(unittest.TestCase):
    """Each malformed review block is refused by name; readiness shows these texts to the owner."""

    def refused(self, text, registry_value):
        with self.assertRaises(ContractError) as caught:
            governance.policy(registry_value, "example/repo")
        self.assertEqual(str(caught.exception), text)

    def test_missing_block(self):
        value = registry()
        del value["repositories"]["example/repo"]["governance_review"]
        self.refused("Repository example/repo has no governance_review or dependency_review block", value)
        self.refused("Repository example/repo is not registered", {"repositories": {}})

    def test_block_that_is_not_an_object(self):
        value = registry()
        value["repositories"]["example/repo"]["governance_review"] = ["enabled"]
        self.refused("Governance block for example/repo is not an object", value)

    def test_malformed_fields(self):
        block, author = "Governance block for example/repo needs ", "Governance author for example/repo needs "
        person = {"login": "person", "type": "User"}
        cases = [("enabled", "yes", "Governance review is disabled for example/repo"),
                 ("checks", ["nope"], "Governance check nope is not registered for example/repo"),
                 ("allowed_paths", ["docs", "/etc"], "Governance allowed path for example/repo is invalid: "
                                                     "Expected a normalized repository-relative path")]
        cases += [(field, bad, block + field) for field in ("authors", "allowed_paths", "registry_fields", "checks")
                  for bad in (None, "docs", [], {})]
        cases += [("registry_fields", bad, block + "registry_fields") for bad in (["checks", ""], ["checks", 3])]
        cases += [("authors", [person, bad], author + "login and type")
                  for bad in ("person", {"login": "person"}, {"type": "User"}, {"login": "", "type": "User"},
                              {"login": "person", "type": ""}, {"login": 3, "type": "User"})]
        for field, bad, text in cases:
            with self.subTest(field=field, bad=bad):
                value = registry()
                value["repositories"]["example/repo"]["governance_review"][field] = bad
                self.refused(text, value)

    def test_the_first_problem_is_named(self):
        value = registry()
        value["repositories"]["example/repo"]["governance_review"].update(
            allowed_paths=[], registry_fields=[], checks=[])
        self.refused("Governance block for example/repo needs allowed_paths", value)


class RegistryChangeTests(unittest.TestCase):
    def test_a_removed_repository_needs_a_human_merge(self):
        head = scan_registry()
        del head["repositories"]["d3-corp/corp-integrated-dashboard"]
        with self.assertRaisesRegex(ContractError, "removed repository d3-corp/corp-integrated-dashboard"):
            governance.registry_changes(scan_registry(), head, ["checks"])

    def test_changes_are_sorted_and_an_added_or_removed_field_counts(self):
        base, head = scan_registry(), scan_registry()
        head["repositories"]["example/repo"]["documentation_entrypoints"] = ["README.md"]
        del head["repositories"]["d3-corp/corp-integrated-dashboard"]["allowed_scope"]
        changes = governance.registry_changes(base, head, ["documentation_entrypoints", "allowed_scope"])
        self.assertEqual(changes, [
            {"repo": "d3-corp/corp-integrated-dashboard", "field": "allowed_scope",
             "before": ["README.md", "docs"], "after": None},
            {"repo": "example/repo", "field": "documentation_entrypoints", "before": None, "after": ["README.md"]}])
        self.assertIn("Registry change to example/repo.documentation_entrypoints is justified and consistent: "
                      '{"after": ["README.md"], "before": null}', governance.criteria(["a"], changes, ["unit"]))


class EligibilityRefusalTests(GovernanceFixture):
    def test_the_merge_app_cannot_author(self):
        bot = {"login": "codex-bot[bot]", "type": "Bot"}
        self.registry["repositories"]["example/repo"]["governance_review"]["authors"].append(bot)
        record = self.intake(pull=pull(author=(bot["login"], bot["type"])))
        self.assertEqual((record["phase"], record["reason"]),
                         ("ineligible", "The merge App cannot author a governance PR"))

    def test_an_unsafe_path_is_ineligible(self):
        record = self.intake(files=["docs/knowledge/../../x"])
        self.assertEqual((record["phase"], record["reason"]),
                         ("ineligible", "Expected a normalized repository-relative path"))

    def test_a_missing_merge_base_registry_is_ineligible(self):
        record = self.intake(files=["config/registry.json"], head_registry=self.registry)
        self.assertEqual((record["phase"], record["reason"]), ("ineligible", "Merge-base registry unavailable"))

    def test_the_first_refusal_wins(self):
        everything = pull(draft=True, base="develop", repo="someone/fork", author=("stranger", "User"))
        steps = [(dict(everything, labels=[{"name": "owner-merge"}]), "Owner merges this PR"),
                 (everything, "Draft PR"),
                 (dict(everything, draft=False), "Base ref is not the registered base branch"),
                 (dict(everything, draft=False, base={"ref": "main"}), "Fork PRs are not eligible"),
                 (pull(author=("stranger", "User")), "Author not allowed"),
                 (pull(), "Changed file is outside the governance allowed paths: README.md")]
        for value, reason in steps:
            with self.subTest(reason=reason):
                self.assertEqual(self.intake(pull=value, files=["README.md", "config/registry.json"])["reason"], reason)


class VerifyRefusalTests(GovernanceFixture):
    def test_evidence_that_does_not_fit_the_record_is_refused(self):
        record = self.intake()
        good = self.evidence(record)
        criterion, check = good["acceptance_evidence"][0], good["checks"][0]
        cases = [
            ({"key": "example/repo#2"}, "Verification key differs from the record"),
            ({"head_sha": C}, "Verification head or base is stale"),
            ({"base_sha": C}, "Verification head or base is stale"),
            ({"acceptance_evidence": good["acceptance_evidence"] + [dict(criterion, evidence="again")]},
             "Every governance criterion needs evidence"),
            ({"checks": [dict(check, id="other")]}, "Governance check set differs"),
            ({"checks": [check, dict(check, evidence="again")]}, "Governance check set differs"),
            ({"checks": [dict(check, commit=C)]}, "Checks must run against the exact head"),
            ({"checks": [dict(check, passed=False)]}, "Passing verdict conflicts with evidence"),
            ({"acceptance_evidence": [dict(item, passed=False) for item in good["acceptance_evidence"]]},
             "Passing verdict conflicts with evidence"),
            ({"corrections": ["Fix it"]}, "Passing verdict conflicts with evidence"),
            ({"verdict": "changes"}, "Change verdict needs actionable corrections"),
        ]
        for changes, text in cases:
            with self.subTest(text=text, changes=sorted(changes)):
                with self.assertRaises(ContractError) as caught:
                    self.gov.verify(KEY, dict(good, **changes))
                self.assertEqual(str(caught.exception), text)
        self.assertEqual(self.gov.get(KEY), record)
        with self.assertRaisesRegex(ContractError, "Unknown governance record"):
            self.gov.verify("example/repo#9", good)


class MergeRefusalTests(GovernanceFixture):
    """What `merge` refuses before, and again right before, each provider write."""

    def edit(self, **changes):
        with self.store.transaction() as db:
            record = dict(json.loads(db.execute("SELECT data FROM pr_reviews").fetchone()[0]), **changes)
            db.execute("INSERT OR REPLACE INTO pr_reviews VALUES(?,?)", (KEY, json.dumps(record)))

    def merge_while(self, act, on="/check-runs"):
        """Merge while `act` happens during the first read whose path contains `on`."""
        app, pending = self.app(), [act]
        original = app.get

        def get(path):
            if on in path and pending:
                pending.pop()(app)
            return original(path)

        app.get = get
        with self.assertRaises(ContractError) as caught:
            self.merge(app)
        self.assertEqual(app.writes, [])
        return str(caught.exception), self.gov.get(KEY)

    def test_unknown_record_and_missing_verification(self):
        with self.assertRaisesRegex(ContractError, "Unknown governance record"):
            self.merge(self.app())
        good = self.verified()["verification"]
        for bad in (None, dict(good, verdict="changes"), dict(good, head_sha=C)):
            with self.subTest(verification=bad and (bad["verdict"], bad["head_sha"])):
                self.edit(verification=bad)
                app = self.app()
                with self.assertRaisesRegex(ContractError, "Passing governance verification of the head is required"):
                    self.merge(app)
                self.assertEqual(app.writes, [])

    def test_veto_before_a_write_escalates(self):
        self.verified()
        veto = {"user": {"login": "person", "type": "User"}, "state": "CHANGES_REQUESTED", "commit_id": A}
        error, record = self.merge_while(lambda app: app.review_list.append(veto))
        self.assertEqual(error, "A human requested changes; escalate instead of merging")
        self.assertEqual((record["phase"], record["reason"]), ("escalated", "A human requested changes"))

    def test_base_move_before_a_write_resets(self):
        self.verified()
        error, record = self.merge_while(lambda app: setattr(app, "base_tip", C))
        self.assertEqual(error, "PR base moved; verify again")
        self.assertEqual((record["phase"], record["verification"], record["merge_steps"]), ("verifying", None, {}))

    def test_head_move_before_a_write_resets(self):
        self.verified()
        error, record = self.merge_while(lambda app: app.pulls[1]["head"].update(sha=C))
        self.assertEqual(error, "PR head or target branch moved; scan and verify again")
        self.assertEqual((record["phase"], record["verification"], record["merge_steps"]), ("verifying", None, {}))

    def test_a_record_withdrawn_during_the_reads_stops_the_write(self):
        self.verified()
        error, record = self.merge_while(lambda app: self.edit(phase="ineligible"))
        self.assertEqual(error, "Governance record is not awaiting merge")
        self.assertEqual(record["phase"], "ineligible")

    def test_a_record_withdrawn_after_the_intent_stops_the_write(self):
        self.verified()
        original = self.gov._intent

        def intent(key, head, step):
            original(key, head, step)
            self.edit(phase="ineligible")

        self.gov._intent = intent
        error, record = self.merge_while(lambda app: None)
        self.assertEqual(error, "Governance authorization changed before provider write")
        self.assertEqual(record["merge_steps"], {"intent": "check:" + A})

    def test_a_moved_record_head_refuses_every_step(self):
        self.verified()
        for step in (lambda: self.gov._step(KEY, C, "check", C), lambda: self.gov._intent(KEY, C, "check"),
                     lambda: self.gov.withdraw(KEY, C, "moved")):
            with self.assertRaisesRegex(ContractError, "Governance record head moved"):
                step()

    def test_an_unknown_record_refuses_every_step_and_is_not_created(self):
        for step in (lambda: self.gov._step(KEY, A, "check", A), lambda: self.gov._intent(KEY, A, "check"),
                     lambda: self.gov.withdraw(KEY, A, "unknown")):
            with self.assertRaisesRegex(ContractError, "Governance record head moved"):
                step()
        self.assertEqual(self.gov.list(), [])

    def test_an_intent_outside_awaiting_merge_saves_nothing(self):
        record = self.intake()
        with self.assertRaisesRegex(ContractError, "Governance record is not awaiting merge"):
            self.gov._intent(KEY, A, "check")
        self.assertEqual(self.gov.get(KEY), record)

    def test_an_edit_is_saved_at_the_end_and_dropped_when_it_raises(self):
        self.verified()
        with self.gov._edit(KEY, A) as record:
            record["reason"] = "kept"
        self.assertEqual(self.gov.get(KEY)["reason"], "kept")
        with self.assertRaisesRegex(ContractError, "stop"):
            with self.gov._edit(KEY, A) as record:
                record["reason"] = "dropped"
                raise ContractError("stop")
        self.assertEqual(self.gov.get(KEY)["reason"], "kept")

    def test_a_head_moved_during_the_read_back_keeps_no_receipt(self):
        self.verified()

        def confirm(*_):
            self.edit(head_sha=C)
            return {"accepted_commit": A}

        with mock.patch("contract_master.governance.github.confirm", side_effect=confirm):
            with self.assertRaisesRegex(ContractError, "Governance record head moved"):
                self.gov.recover(KEY, self.app().get)
        record = self.gov.get(KEY)
        self.assertEqual((record["phase"], record["merge_receipt"]), ("awaiting_merge", None))

    def test_only_a_record_awaiting_merge_is_recovered(self):
        self.intake()
        with self.assertRaisesRegex(ContractError, "Only a record awaiting merge can be recovered"):
            self.gov.recover(KEY, self.app().get)


class CheckoutTests(unittest.TestCase):
    def _repo(self, root):
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"],
                       check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
        (root / "config").mkdir()
        (root / "config/registry.json").write_text(json.dumps({"marker": "initial"}) + "\n")
        subprocess.run(["git", "-C", str(root), "add", "config/registry.json"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

    def test_clean_own_registry_returns_head_and_reads_registry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            head = self._repo(root)
            checkout = governance.Checkout(root)
            self.assertEqual(checkout.head("review-scan"), head)
            self.assertEqual(checkout.read_registry(), {"marker": "initial"})
            (root / "untracked.txt").write_text("new\n")
            self.assertEqual(checkout.head("review-scan"), head)
            (root / "config/registry.json").write_text(json.dumps({"marker": "dirty"}) + "\n")
            with self.assertRaisesRegex(ContractError, "clean checkout"):
                checkout.head("review-scan")

    def test_refuses_foreign_registry_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._repo(root)
            foreign = root / "other.json"
            foreign.write_text("{}\n")
            checkout = governance.Checkout(root, foreign)
            with self.assertRaisesRegex(ContractError, "config/registry.json"):
                checkout.head("review-gap")


class TaskWorkflowTests(WorkflowFixture):
    def test_task_workflow_still_works_with_governance_row(self):
        self.start()
        self.implement()
        with self.manager.store.transaction() as db:
            db.execute("INSERT INTO pr_reviews VALUES(?,?)", (KEY, json.dumps({"key": KEY})))
        app = FakeApp()
        self.manager.open_pr(self.task_id, self.token, app)
        self.manager.verify(self.task_id, self.token, self.verification())
        receipt = self.manager.codex_merge(self.task_id, self.token, app, app.get)
        self.assertEqual(receipt["merged_commit"], C)
        self.assertEqual(self.manager.task(self.task_id)["merge_steps"]["merged"], B)


if __name__ == "__main__":
    unittest.main()
