"""Renovate PRs merge only through the governance gates (`dependency_review`, D3S-191)."""
import argparse
import copy
import json
import unittest
from unittest import mock

from contract_master import governance, readiness
from contract_master.__main__ import review_merge, trusted_checkout
from contract_master.contracts import ROOT, ContractError, ProviderError
from support import A, B, C
from test_governance import MB, GovernanceFixture, pull

BOT = ("d3hl-renovate[bot]", "Bot")
PRODUCT = "example/product"
KEY = PRODUCT + "#1"
FILES = ["package.json", "package-lock.json"]


def commit(sha=A, author=BOT, committer="web-flow", verified=True):
    return {"sha": sha, "author": author and {"login": author[0], "type": author[1]},
            "committer": committer and {"login": committer, "type": "User"},
            "commit": {"verification": {"verified": verified}}}


def renovate_pull(number=1, head=A, ref="renovate/weekly", author=BOT, **kwargs):
    value = pull(number=number, head=head, author=author, repo=PRODUCT, **kwargs)
    value["html_url"] = "https://github.com/" + PRODUCT + "/pull/" + str(number)
    value["head"]["ref"] = ref
    value.update(commits=1, changed_files=len(FILES))
    return value


class DependencyFixture(GovernanceFixture):
    def setUp(self):
        super().setUp()
        product = copy.deepcopy(self.registry["repositories"]["example/repo"])
        del product["governance_review"]
        product["url"] = "https://github.com/" + PRODUCT
        product["dependency_review"] = {"enabled": True, "authors": [{"login": BOT[0], "type": BOT[1]}],
                                        "allowed_paths": list(FILES), "checks": ["unit"]}
        self.registry["repositories"][PRODUCT] = product
        self.block = product["dependency_review"]
        self.pull = renovate_pull()

    def intake(self, **overrides):
        return super().intake(**{"repo_id": PRODUCT, "files": list(FILES), "commits": [commit()], **overrides})

    def merge(self, app, base=B):
        from support import FakeReader
        return self.gov.merge(self.lease, KEY, app, FakeReader(app), lambda: base)


class EligibilityTests(DependencyFixture):
    def test_renovate_pr_within_the_paths_is_recorded(self):
        record = self.intake()
        self.assertEqual((record["phase"], record["key"], record["kind"]), ("verifying", KEY, "dependency_review"))
        self.assertEqual(list(record["checks"]), ["unit"])
        self.assertTrue(any("release notes" in item for item in record["criteria"]))
        self.assertFalse(any("governance" in item for item in record["criteria"]))

    def test_anything_else_is_left_to_a_person(self):
        person = ("person", "User")
        cases = {
            "out of path": ({"files": FILES + ["src/index.ts"]}, "src/index.ts"),
            "registry file": ({"files": ["config/registry.json"]}, "config/registry.json"),
            "wrong author": ({"pull": renovate_pull(author=person)}, "Author not allowed"),
            "same login, not a bot": ({"pull": renovate_pull(author=(BOT[0], "User"))}, "Author not allowed"),
            "other branch": ({"pull": renovate_pull(ref="topic")}, "branch"),
            "human commit": ({"commits": [commit(B, person), commit()]}, "Commit " + B),
            "unknown author": ({"commits": [commit(author=None)]}, "Commit " + A),
            "spoofed author": ({"commits": [commit(verified=False)]}, "Commit " + A),
            "signed by somebody else": ({"commits": [commit(committer="person")]}, "Commit " + A),
            "no committer": ({"commits": [commit(committer=None)]}, "Commit " + A),
            "truthy, not true": ({"commits": [commit(verified="yes")]}, "Commit " + A),
            "draft": ({"pull": renovate_pull(draft=True)}, "Draft"),
        }
        for name, (changes, reason) in cases.items():
            with self.subTest(name=name):
                self.setUp()
                record = self.intake(**changes)
                self.assertEqual(record["phase"], "ineligible")
                self.assertIn(reason, record["reason"])

    def test_owner_merge_label_still_wins(self):
        record = self.intake(pull=dict(renovate_pull(), labels=[{"name": "owner-merge"}]))
        self.assertEqual(record["reason"], "Owner merges this PR")

    def test_missing_commit_list_is_never_eligible(self):
        for commits in (None, []):
            with self.subTest(commits=commits), self.assertRaises(ContractError):
                self.intake(commits=commits)
        self.assertEqual(self.gov.list(), [])


class PolicyTests(DependencyFixture):
    def refused(self, text):
        with self.assertRaisesRegex(ContractError, text):
            governance.policy(self.registry, PRODUCT)

    def test_block_is_validated(self):
        for field, value, text in (("authors", [{"login": "person", "type": "User"}], "Bot"),
                                   ("authors", [], "authors"), ("allowed_paths", [], "allowed_paths"),
                                   ("allowed_paths", ["../x"], "allowed path"), ("checks", ["nope"], "not registered"),
                                   ("enabled", False, "disabled")):
            with self.subTest(field=field, value=value):
                self.setUp()
                self.block[field] = value
                self.refused(text)

    def test_one_repository_cannot_have_both_blocks(self):
        self.registry["repositories"][PRODUCT]["governance_review"] = copy.deepcopy(
            self.registry["repositories"]["example/repo"]["governance_review"])
        self.refused("both")

    def test_block_changes_stay_human_merged_even_if_listed(self):
        head = copy.deepcopy(self.registry)
        head["repositories"][PRODUCT]["dependency_review"]["allowed_paths"].append("src")
        with self.assertRaisesRegex(ContractError, "needs a human merge"):
            governance.registry_changes(self.registry, head, ["dependency_review"])

    def test_doctor_reports_a_broken_block(self):
        registry = json.loads((ROOT / "config/registry.json").read_text())
        self.assertEqual([b for b in readiness.report(registry)["blockers"] if "ependency" in b], [])
        registry["repositories"]["d3hl/subscription-tracker"]["dependency_review"]["checks"] = ["nope"]
        self.assertTrue(any("nope" in blocker for blocker in readiness.report(registry)["blockers"]))

    def test_rollout_starts_with_subscription_tracker_only(self):
        repos = json.loads((ROOT / "config/registry.json").read_text())["repositories"]
        self.assertEqual([name for name, repo in repos.items() if "dependency_review" in repo],
                         ["d3hl/subscription-tracker"])
        block = repos["d3hl/subscription-tracker"]["dependency_review"]
        self.assertEqual(block["authors"], [{"login": "d3hl-renovate[bot]", "type": "Bot"}])
        self.assertEqual(sorted(block["allowed_paths"]), ["package-lock.json", "package.json"])
        self.assertEqual(sorted(block["checks"]), ["test", "typecheck"])


class LifecycleTests(DependencyFixture):
    def test_merges_after_verification_at_the_exact_head(self):
        self.verified()
        merged = self.merge(self.app())
        self.assertEqual((merged["phase"], merged["merge_receipt"]["accepted_commit"]), ("merged", A))

    def test_unverified_record_is_never_merged(self):
        self.intake()
        app = self.app()
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(app.writes, [])

    def test_moved_head_resets(self):
        self.verified()
        record = self.intake(pull=renovate_pull(head=C), commits=[commit(C)])
        self.assertEqual((record["phase"], record["head_sha"], record["verification"]), ("verifying", C, None))

    def test_human_commit_after_verification_withdraws_the_record(self):
        self.verified()
        record = self.intake(pull=renovate_pull(head=C), commits=[commit(), commit(C, ("person", "User"))])
        self.assertEqual((record["phase"], record["verification"]), ("ineligible", None))

    def test_human_change_request_vetoes(self):
        self.verified()
        app = self.app()
        app.review_list.append({"user": {"login": "person", "type": "User"}, "state": "CHANGES_REQUESTED",
                                "commit_id": A})
        with self.assertRaises(ContractError):
            self.merge(app)
        self.assertEqual(app.writes, [])
        self.assertEqual(self.gov.get(KEY)["phase"], "escalated")

    def test_first_changes_verdict_goes_to_a_person(self):
        self.assertEqual(self.verified("changes")["phase"], "escalated")

    def test_policy_change_withdraws_the_approval_and_a_rescan_adopts_the_new_policy(self):
        self.verified()
        self.block["checks"].append("other")
        app = self.app()
        with self.assertRaisesRegex(ContractError, "policy changed"):
            self.merge(app)
        self.assertEqual(app.writes, [])
        withdrawn = self.gov.get(KEY)
        self.assertEqual((withdrawn["phase"], withdrawn["verification"]), ("ineligible", None))
        rescanned = self.intake()  # same head and base
        self.assertEqual((rescanned["phase"], sorted(rescanned["checks"])), ("verifying", ["other", "unit"]))
        self.assertIn("other", " ".join(rescanned["criteria"]))
        self.gov.verify(self.lease, KEY, self.evidence(rescanned))
        self.assertEqual(self.merge(app)["phase"], "merged")

    def test_narrowed_paths_withdraw_the_approval_for_good(self):
        self.verified()
        self.block["allowed_paths"].remove("package-lock.json")
        with self.assertRaisesRegex(ContractError, "policy changed"):
            self.merge(self.app())
        self.assertEqual(self.intake()["phase"], "ineligible")

    def test_policy_change_after_a_merge_attempt_reads_the_merge_back(self):
        self.verified()
        self.gov._intent(self.lease, KEY, A, "merge")
        self.block["checks"].append("other")
        app = self.merged_on_github()
        merged = self.merge(app)
        self.assertEqual((merged["phase"], merged["merge_receipt"]["accepted_commit"]), ("merged", A))
        self.assertEqual(app.writes, [("merge", 1, A)], "recovery only reads")

    def test_policy_change_after_a_merge_attempt_without_a_merge_writes_nothing(self):
        self.verified()
        self.gov._intent(self.lease, KEY, A, "merge")
        self.block["checks"].append("other")
        app = self.app()
        with self.assertRaisesRegex(ContractError, "policy changed"):
            self.merge(app)
        self.assertEqual(app.writes, [])
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def merged_on_github(self):
        app = self.app()
        app.merge(1, A)
        return app

    def test_receipt_of_a_finished_merge_is_recovered_with_the_block_off(self):
        self.verified()
        app = self.merged_on_github()
        self.block["enabled"] = False
        from support import FakeReader
        record = self.gov.recover(self.lease, KEY, FakeReader(app))
        self.assertEqual((record["phase"], record["merge_receipt"]["accepted_commit"]), ("merged", A))
        self.assertEqual(app.writes, [("merge", 1, A)], "recovery only reads")

    def test_recovery_never_invents_a_merge(self):
        self.verified()
        from support import FakeReader
        with self.assertRaises(ContractError):
            self.gov.recover(self.lease, KEY, FakeReader(self.app()))
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def test_live_merge_needs_a_registry_checkout_at_the_governance_tip(self):
        self.verified()
        arguments = argparse.Namespace(command="review-merge", key=KEY, lease=self.lease, live=True, registry="r")

        class Tips:
            def __init__(self, tip):
                self.tip = tip

            def base_tip(self, name, branch):
                return self.tip

        with mock.patch("contract_master.__main__.checkout_head", return_value=B):
            with self.assertRaisesRegex(ContractError, "review-refresh"):
                trusted_checkout(self.registry, arguments, Tips(C))
            self.assertEqual(trusted_checkout(self.registry, arguments, Tips(B)), B)
            del self.registry["repositories"]["example/repo"]["governance_review"]
            with self.assertRaisesRegex(ContractError, "proves"):
                trusted_checkout(self.registry, arguments, Tips(B))
        with mock.patch("contract_master.__main__.trusted_checkout", side_effect=ContractError("stale checkout")), \
                mock.patch.object(governance.Governance, "merge") as merge, \
                mock.patch("contract_master.__main__.github_app.RepoApp"):
            with self.assertRaisesRegex(ContractError, "stale checkout"):
                review_merge(self.store, self.registry, arguments)
        merge.assert_not_called()

    def test_live_merge_with_the_block_off_only_recovers(self):
        self.verified()
        self.block["enabled"] = False
        arguments = argparse.Namespace(command="review-merge", key=KEY, lease=self.lease, live=True)
        with mock.patch.object(governance.Governance, "recover", return_value={"phase": "merged"}) as recover, \
                mock.patch.object(governance.Governance, "merge") as merge, \
                mock.patch("contract_master.__main__.github.GitHub"):
            self.assertEqual(review_merge(self.store, self.registry, arguments), {"phase": "merged"})
        recover.assert_called_once()
        merge.assert_not_called()


class ScanAPI:
    def __init__(self, test):
        self.pulls, self.commits = {1: renovate_pull()}, {1: [commit()]}
        self.tips, self.fail, self.calls = {"example/repo": B, PRODUCT: C}, None, []

    def __call__(self, path):
        self.calls.append(path)
        name, _, rest = path[len("repos/"):].partition("/pulls")
        if self.fail and path.startswith("repos/" + self.fail):
            raise ProviderError("GitHub read failed")
        if "/commits/" in path:
            return {"sha": self.tips[path[len("repos/"):].split("/commits/")[0]]}
        if "/compare/" in path:
            return {"merge_base_commit": {"sha": MB}}
        if rest.startswith("?"):
            return list(self.pulls.values()) if name == PRODUCT else []
        number = int(rest.split("/")[1])
        if "/files" in rest:
            return [{"filename": item} for item in FILES]
        if "/commits" in rest:
            return self.commits[number]
        return self.pulls[number]


class ScanTests(DependencyFixture):
    def setUp(self):
        super().setUp()
        self.api = ScanAPI(self)

    def scan(self, checkout=B):
        return governance.scan(self.gov, governance.GitHubReader(api=self.api), self.registry, self.lease,
                               lambda tip: tip == checkout)["records"]

    def test_product_repository_is_bound_to_its_own_tip(self):
        self.scan()
        record = self.gov.get(KEY)
        self.assertEqual((record["phase"], record["base_sha"], record["merge_base_sha"]), ("verifying", C, MB))

    def test_stale_checkout_stops_before_any_product_read(self):
        self.registry["repositories"] = dict(reversed(list(self.registry["repositories"].items())))
        with self.assertRaisesRegex(ContractError, "not the base branch tip"):
            self.scan(checkout=A)
        self.assertFalse(any(PRODUCT in path for path in self.api.calls))

    def test_without_a_governance_repository_nothing_proves_the_registry(self):
        del self.registry["repositories"]["example/repo"]["governance_review"]
        with self.assertRaisesRegex(ContractError, "trusted"):
            self.scan()

    def test_unreadable_product_repository_is_a_retry(self):
        self.api.fail = PRODUCT
        rows = self.scan()
        self.assertEqual([(row["repo"], row["retry"]) for row in rows], [(PRODUCT, True)])

    def test_incomplete_or_moved_commit_list_is_a_retry(self):
        for commits, count in (([commit()], 2), ([commit(C)], 1), (["bad"], 1), ([], 0), ([commit()] * 250, 250)):
            with self.subTest(commits=len(commits), count=count):
                self.api.pulls[1]["commits"] = count
                self.api.commits[1] = commits
                # GitHub answers in pages of 100; the list is cut at 250 commits.
                self.api.commits[1] = commits[:99] if count == 250 else commits
                self.assertTrue(self.scan()[0]["retry"])
                self.assertIsNone(self.gov.get(KEY))

    def test_turning_the_block_off_withdraws_unmerged_approvals(self):
        self.scan()
        self.gov.verify(self.lease, KEY, self.evidence(self.gov.get(KEY)))
        self.block["enabled"] = False
        self.api.calls.clear()
        self.scan()
        record = self.gov.get(KEY)
        self.assertEqual(record["phase"], "ineligible")
        self.assertIn("disabled", record["reason"])
        self.assertFalse(any(PRODUCT in path for path in self.api.calls), "a disabled repository is not read")
        self.block["enabled"] = True
        self.scan()
        self.assertEqual(self.gov.get(KEY)["phase"], "verifying", "turning it on again reviews afresh")

    def test_a_stale_checkout_withdraws_nothing(self):
        self.scan()
        self.gov.verify(self.lease, KEY, self.evidence(self.gov.get(KEY)))
        self.block["enabled"] = False
        with self.assertRaisesRegex(ContractError, "not the base branch tip"):
            self.scan(checkout=A)
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def test_a_record_whose_merge_may_have_happened_waits_for_recovery(self):
        self.scan()
        record = self.gov.verify(self.lease, KEY, self.evidence(self.gov.get(KEY)))
        self.gov._intent(self.lease, KEY, record["head_sha"], "merge")
        self.block["enabled"] = False
        self.scan()
        self.assertEqual(self.gov.get(KEY)["phase"], "awaiting_merge")

    def test_person_pr_in_a_product_repository_gets_no_record(self):
        self.api.pulls[1] = renovate_pull(author=("person", "User"))
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.gov.list(), [])


class GapTests(DependencyFixture):
    def test_product_pr_number_does_not_mark_a_governance_pr_recorded(self):
        self.intake()
        numbers = governance._merged_commits(self.store, "example/repo")[2]
        self.assertEqual(numbers, set())
        self.assertEqual(governance._merged_commits(self.store, PRODUCT)[2], {1})


if __name__ == "__main__":
    unittest.main()
