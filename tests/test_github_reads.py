import base64
import subprocess
import unittest
import unittest.mock

from contract_master import github
from contract_master.contracts import ContractError, ProviderError

REPO = "https://github.com/example/repo"
A, B, C = "a" * 40, "b" * 40, "c" * 40


def pull_json(**changes):
    value = {"number": 7, "state": "open", "html_url": REPO + "/pull/7", "head": {"sha": B, "ref": "task/x",
             "repo": {"full_name": "example/repo"}}, "base": {"ref": "main"},
             "user": {"login": "person", "type": "User"}}
    value.update(changes)
    return value


class Paths:
    """A GitHub that answers request paths from a dict; records every path asked."""
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, path):
        self.calls.append(path)
        answer = self.answers[path]
        return answer(path) if callable(answer) else answer


class PullTests(unittest.TestCase):
    def test_merged_comes_from_either_field(self):
        for changes, merged in (({"merged": True}, True), ({"merged_at": "2026-12-01T00:00:00Z"}, True),
                                ({"merged": False, "merged_at": None}, False), ({}, False)):
            with self.subTest(changes=changes):
                reads = github.RepoReads(REPO, Paths({"repos/example/repo/pulls/7": pull_json(**changes)}))
                self.assertIs(reads.pull(7).merged, merged)

    def test_pull_carries_the_facts_callers_use(self):
        reads = github.RepoReads(REPO, Paths({"repos/example/repo/pulls/7": pull_json(
            merged=True, merged_by={"login": "codex[bot]", "type": "Bot"}, merge_commit_sha=C,
            labels=[{"name": "owner-merge"}, "bad", {"name": None}], draft=True, changed_files=2, commits=1,
            mergeable_state="clean")}))
        pull = reads.pull(7)
        self.assertEqual((pull.number, pull.url, pull.state, pull.head_sha, pull.head_ref, pull.head_repo,
                          pull.base_ref), (7, REPO + "/pull/7", "open", B, "task/x", "example/repo", "main"))
        self.assertEqual((pull.author, pull.merged_by), (("person", "User"), ("codex[bot]", "Bot")))
        self.assertEqual((pull.merge_commit_sha, pull.labels, pull.draft, pull.changed_files, pull.commits,
                          pull.mergeable_state), (C, ("owner-merge",), True, 2, 1, "clean"))

    def test_fields_a_list_reply_leaves_out_are_none(self):
        reply = pull_json()
        reply["head"].pop("repo")
        reads = github.RepoReads(REPO, Paths({"repos/example/repo/pulls/7": reply}))
        pull = reads.pull(7)
        self.assertEqual((pull.merged_by, pull.head_repo, pull.changed_files, pull.commits, pull.mergeable_state),
                         (None, None, None, None, None))
        self.assertEqual((pull.draft, pull.labels), (False, ()))

    def test_unreadable_pull_is_refused(self):
        broken = [{"head": None}, {"head": {"ref": "x"}}, {"head": {"sha": ""}}, {"head": {"sha": 5}}, {"base": {}},
                  {"base": None}, {"base": {"ref": ""}}, {"base": {"ref": 5}}, {"number": "7"}, {"number": True}, {"state": None}]
        for changes in broken:
            with self.subTest(changes=changes):
                reads = github.RepoReads(REPO, Paths({"repos/example/repo/pulls/7": pull_json(**changes)}))
                with self.assertRaises(ProviderError):
                    reads.pull(7)
        reads = github.RepoReads(REPO, Paths({"repos/example/repo/pulls/7": ["not", "a", "pull"]}))
        with self.assertRaises(ProviderError):
            reads.pull(7)

    def test_a_head_repository_is_an_object_or_absent(self):
        # GitHub sends null when the fork was deleted.
        for repo, name in (({"full_name": "fork/repo"}, "fork/repo"), (None, None)):
            with self.subTest(repo=repo):
                self.assertEqual(github.parse_pull(pull_json(head={"sha": B, "repo": repo})).head_repo, name)
        for repo in ("fork/repo", ["fork/repo"], 5, True, "", [], 0, False):
            with self.subTest(repo=repo), self.assertRaises(ProviderError):
                github.parse_pull(pull_json(head={"sha": B, "repo": repo}))

    def test_only_registered_github_repositories(self):
        for url in ("https://example.com/repo", "https://github.com/example", "https://github.com/a/b/c"):
            with self.subTest(url=url), self.assertRaises(ContractError):
                github.RepoReads(url, Paths({}))
        self.assertEqual(github.RepoReads(REPO + ".git", Paths({})).name, "example/repo")


def pages(items, size=100):
    """A paged answer: page N of `items`, `size` per page."""
    def answer(path):
        page = int(path.rsplit("page=", 1)[1])
        return items[(page - 1) * size:page * size]
    return answer


class Endless:
    """A GitHub whose lists never end. It stops a read that ignores the page cap, which would otherwise
    fill the machine's memory instead of failing its test."""
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, path):
        self.calls.append(path)
        if len(self.calls) > 5:
            raise AssertionError("read past the page cap")
        return self.answer(path)


class PagingTests(unittest.TestCase):
    def test_reads_every_page_until_a_short_page(self):
        replies = [pull_json(number=n) for n in range(1, 151)]
        get = Paths({"repos/example/repo/pulls?state=open&per_page=100&page=1": pages(replies),
                     "repos/example/repo/pulls?state=open&per_page=100&page=2": pages(replies)})
        self.assertEqual(github.RepoReads(REPO, get).open_pull_numbers(), list(range(1, 151)))

    def test_open_pull_entry_without_a_number_is_none(self):
        get = Paths({"repos/example/repo/pulls?state=open&per_page=100&page=1": [{"number": 3}, {}, "bad",
                                                                                {"number": True}]})
        self.assertEqual(github.RepoReads(REPO, get).open_pull_numbers(), [3, None, None, None])

    def test_every_list_refuses_after_the_page_cap(self):
        full = [pull_json(number=n) for n in range(100)]
        reviews = [{"user": {"login": "x", "type": "User"}, "state": "APPROVED", "commit_id": B}] * 100
        reads_of = {
            "open_pull_numbers": (lambda reads: reads.open_pull_numbers(), full),
            "reviews": (lambda reads: reads.reviews(7), reviews),
            "files": (lambda reads: reads.files(7), [{"filename": "a"}] * 100),
            "commits": (lambda reads: reads.commits(7), [{"sha": A}] * 100),
            "check runs": (lambda reads: reads.checks(B), {"check_runs": [run(1, "tests")] * 100}),
        }
        for name, (read, page) in reads_of.items():
            with self.subTest(read=name):
                get = Endless(lambda path: page)
                with unittest.mock.patch.object(github, "MAX_PAGES", 2):
                    with self.assertRaises(ProviderError):
                        read(github.RepoReads(REPO, get))
                self.assertEqual(len(get.calls), 2)

    def test_commit_statuses_refuse_after_the_page_cap(self):
        get = Endless(lambda path: {"check_runs": []} if "/check-runs" in path
                      else {"statuses": [{"context": "ci", "state": "success"}] * 100})
        with unittest.mock.patch.object(github, "MAX_PAGES", 2):
            with self.assertRaises(ProviderError):
                github.RepoReads(REPO, get).checks(B)
        self.assertEqual(len([path for path in get.calls if "/status?" in path]), 2)

    def test_a_list_reply_that_is_not_a_list_is_refused(self):
        with self.assertRaises(ProviderError):
            github.RepoReads(REPO, lambda path: {"message": "bad"}).open_pull_numbers()

CODEX = {"login": "codex[bot]", "type": "Bot"}


def review(login, kind, state, commit=B):
    return {"user": {"login": login, "type": kind}, "state": state, "commit_id": commit}


class ReviewsTests(unittest.TestCase):
    def reviews(self, *items):
        return github.RepoReads(REPO, Paths({"repos/example/repo/pulls/7/reviews?per_page=100&page=1":
                                             list(items)})).reviews(7)

    def test_latest_decision_per_reviewer_counts(self):
        reviews = self.reviews(review("codex[bot]", "Bot", "APPROVED"), review("person", "User", "CHANGES_REQUESTED"),
                               review("person", "User", "COMMENTED"))
        self.assertTrue(reviews.approved_by(CODEX, B))
        self.assertFalse(reviews.approved_by(CODEX, A))
        self.assertTrue(reviews.veto)
        reviews = self.reviews(review("person", "User", "CHANGES_REQUESTED"), review("person", "User", "APPROVED"),
                               review("codex[bot]", "Bot", "APPROVED"), review("codex[bot]", "Bot", "DISMISSED"))
        self.assertFalse(reviews.veto)
        self.assertFalse(reviews.approved_by(CODEX, B))

    def test_a_pending_review_replaces_no_decision(self):
        # GitHub shows a pending review only to its author, such as the owner's `gh` sign-in.
        self.assertTrue(self.reviews(review("person", "User", "CHANGES_REQUESTED"),
                                     review("person", "User", "PENDING")).veto)
        self.assertTrue(self.reviews(review("codex[bot]", "Bot", "APPROVED"),
                                     review("codex[bot]", "Bot", "PENDING")).approved_by(CODEX, B))

    def test_an_approval_without_a_commit_approves_nothing(self):
        approval = review("codex[bot]", "Bot", "APPROVED")
        del approval["commit_id"]
        self.assertFalse(self.reviews(approval).approved_by(CODEX, B))

    def test_a_bot_cannot_veto(self):
        self.assertFalse(self.reviews(review("other[bot]", "Bot", "CHANGES_REQUESTED")).veto)

    def test_unreadable_reviews_are_refused(self):
        for entry in ({"state": "APPROVED"}, {"state": "APPROVED", "user": None}, "bad"):
            with self.subTest(entry=entry), self.assertRaises(ProviderError):
                self.reviews(entry)


def run(id_, name, status="completed", conclusion="success"):
    return {"id": id_, "name": name, "status": status, "conclusion": conclusion, "head_sha": B}


def app_run(id_, name, app_id, conclusion, status="completed"):
    return dict(run(id_, name, status, conclusion), app={"id": app_id})


class ChecksTests(unittest.TestCase):
    def checks(self, runs, statuses):
        runs_path = "repos/example/repo/commits/" + B + "/check-runs?per_page=100&page="
        status_path = "repos/example/repo/commits/" + B + "/status?per_page=100&page="

        def get(path):
            page = int(path.rsplit("page=", 1)[1])
            if path.startswith(runs_path):
                return {"check_runs": runs[(page - 1) * 100:page * 100]}
            if path.startswith(status_path):
                return {"statuses": statuses[(page - 1) * 100:page * 100]}
            raise AssertionError(path)
        return github.RepoReads(REPO, get).checks(B)

    def test_latest_run_per_name_and_every_status(self):
        runs = [run(i, "lint-" + str(i)) for i in range(100)] + [run(200, "tests", conclusion="failure"),
                                                               run(201, "build", conclusion="failure"),
                                                               run(202, "build"), run(203, "e2e", "in_progress", None)]
        statuses = [{"context": "ok-" + str(i), "state": "success"} for i in range(100)]
        statuses += [{"context": "legacy", "state": "error"}, {"context": "review", "state": "pending"}]
        self.assertEqual(self.checks(runs, statuses), {"pending": ["e2e", "review"], "failed": ["legacy", "tests"],
                                                     "failed_sources": []})

    def test_the_newest_run_counts_in_any_list_order(self):
        newest_first = [run(2, "tests"), run(1, "tests", conclusion="failure")]
        for runs in (newest_first, newest_first[::-1]):
            with self.subTest(ids=[item["id"] for item in runs]):
                self.assertEqual(self.checks(runs, []), {"pending": [], "failed": [], "failed_sources": []})

    def test_each_failed_conclusion_counts_as_failed(self):
        # Without one of them, the merge routine would answer "waiting" every turn instead of stopping.
        for conclusion, failed in (("failure", ["tests"]), ("cancelled", ["tests"]), ("timed_out", ["tests"]),
                                   ("action_required", ["tests"]), ("startup_failure", ["tests"]),
                                   ("stale", ["tests"]),
                                   ("success", []), ("neutral", []), ("skipped", [])):
            with self.subTest(conclusion=conclusion):
                self.assertEqual(self.checks([run(1, "tests", conclusion=conclusion)], [])["failed"], failed)

    def test_a_running_check_has_a_null_conclusion(self):
        self.assertEqual(self.checks([run(1, "tests", "in_progress", None)], []),
                         {"pending": ["tests"], "failed": [], "failed_sources": []})

    def test_latest_run_per_name_and_app_and_where_each_failure_came_from(self):
        runs = [app_run(1, "unit", 15368, "failure"), app_run(2, "unit", 99, "success"),
                app_run(3, "lint", 15368, "success"), app_run(4, "lint", 15368, "failure"),
                run(5, "e2e", conclusion="failure"), app_run(6, "slow", 15368, None, "queued"),
                app_run(7, "slow", 99, None, "in_progress")]
        statuses = [{"context": "unit", "state": "error"}, {"context": "docs", "state": "pending"}]
        self.assertEqual(self.checks(runs, statuses), {
            "pending": ["docs", "slow"], "failed": ["e2e", "lint", "unit"],
            "failed_sources": [["lint", 15368], ["unit", 15368]]})

    def test_an_unbound_check_counts_the_newest_run_of_its_name_from_any_app(self):
        checks = self.checks([app_run(1, "unit", 15368, "failure"), app_run(2, "unit", 99, "success")], [])
        self.assertEqual(checks["failed"], [])
        self.assertEqual(github.failed_required(checks, [github.RequiredCheck("unit", None)]), [])
        self.assertEqual(github.failed_required(checks, [github.RequiredCheck("unit", 15368)]), ["unit"])
        # A run without an App is matched by name too, never as its own source.
        checks = self.checks([run(1, "unit", conclusion="failure"), app_run(2, "unit", 99, "success")], [])
        self.assertEqual(github.failed_required(checks, [github.RequiredCheck("unit", None)]), [])

    def test_failed_required_matches_a_bound_check_only_by_its_app(self):
        checks = {"pending": [], "failed": ["lint", "unit", "docs"],
                  "failed_sources": [["lint", 99], ["unit", 15368]]}
        cases = (([("unit", 15368)], ["unit"]), ([("lint", 15368)], []), ([("docs", 15368)], []),
                 ([("lint", None)], ["lint"]), ([("docs", None)], ["docs"]), ([("other", None)], []),
                 ([("unit", 15368), ("unit", None), ("lint", None)], ["lint", "unit"]))
        for required, failed in cases:
            with self.subTest(required=required):
                self.assertEqual(github.failed_required(checks, [github.RequiredCheck(*item) for item in required]),
                                 failed)

    def test_unreadable_check_runs_and_statuses_are_refused(self):
        good = run(1, "tests")
        for bad in ("text", {**good, "name": None}, {k: v for k, v in good.items() if k != "name"},
                    {k: v for k, v in good.items() if k != "conclusion"},
                    {**good, "id": None}, {**good, "id": True}, {**good, "status": None}, {**good, "conclusion": 5},
                    {**good, "app": "github-actions"}, {**good, "app": {"id": "15368"}}, {**good, "app": {}},
                    {**good, "app": {"id": None}}):
            with self.subTest(run=bad), self.assertRaises(ProviderError):
                self.checks([good, bad], [])
        for bad in ("text", {"state": "failure"}, {"context": "legacy"}, {"context": 5, "state": "failure"},
                    {"context": "legacy", "state": None}):
            with self.subTest(status=bad), self.assertRaises(ProviderError):
                self.checks([], [bad])

    def test_check_runs_reply_must_hold_a_list(self):
        for reply in ({"message": "bad"}, [run(1, "tests", conclusion="failure")]):
            with self.subTest(reply=reply), self.assertRaises(ProviderError):
                github.RepoReads(REPO, lambda path: reply).checks(B)

    def test_required_checks_are_rulesets_and_branch_protection(self):
        rules = [{"type": "deletion"}, {"type": "required_status_checks", "parameters": {"required_status_checks": [
            {"context": "unit (3.9)"}, {"context": "codex-verification"}]}}]
        branch = {"protection": {"required_status_checks": {"contexts": ["unit (3.9)", "lint"]}}}
        reads = github.RepoReads(REPO, Paths({"repos/example/repo/rules/branches/main": rules,
                                              "repos/example/repo/branches/main": branch}))
        self.assertEqual(reads.required_checks("main"), [("codex-verification", None), ("lint", None),
                                                         ("unit (3.9)", None)])
        reads = github.RepoReads(REPO, Paths({"repos/example/repo/rules/branches/main": [],
                                              "repos/example/repo/branches/main": {"protected": False}}))
        self.assertEqual(reads.required_checks("main"), [])

    def test_required_checks_carry_the_app_they_are_bound_to(self):
        # The shapes contract-master's main branch returned on 2026-12-23.
        rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [
            {"context": "unit (3.9)", "integration_id": 15368}, {"context": "codex-verification",
                                                                  "integration_id": 5511451}]}}]
        branch = {"protection": {"required_status_checks": {
            "checks": [{"context": "unit (3.9)", "app_id": 15368}, {"context": "any", "app_id": None},
                       {"context": "explicit-any", "app_id": -1}],
            "contexts": ["unit (3.9)", "any", "explicit-any", "legacy"]}}}
        reads = github.RepoReads(REPO, Paths({"repos/example/repo/rules/branches/main": rules,
                                              "repos/example/repo/branches/main": branch}))
        self.assertEqual(reads.required_checks("main"), [
            ("any", None), ("codex-verification", 5511451), ("explicit-any", None), ("legacy", None),
            ("unit (3.9)", 15368)])
        self.assertEqual(reads.required_checks("main")[1].app_id, 5511451)

    def test_unreadable_branch_rules_are_refused(self):
        rule = {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "unit"}]}}
        cases = [({"required_status_checks": []}, {}), (["bad"], {}), ([{**rule, "parameters": None}], {}),
                 ([{**rule, "parameters": {"required_status_checks": [{"name": "unit"}]}}], {}),
                 ([{**rule, "parameters": {"required_status_checks": [{"context": "unit", "integration_id": "1"}]}}],
                  {}),
                 ([], ["bad"]), ([], {"protection": "on"}), ([], {"protection": {"required_status_checks": []}}),
                 ([], {"protection": {"required_status_checks": {"contexts": [5]}}}),
                 ([], {"protection": {"required_status_checks": {"contexts": "lint"}}}),
                 ([], {"protection": {"required_status_checks": {"contexts": {}}}}),
                 ([], {"protection": {"required_status_checks": {"checks": ""}}}),
                 ([{**rule, "parameters": {"required_status_checks": {}}}], {}),
                 ([{**rule, "parameters": {"required_status_checks": "unit"}}], {}),
                 ([], {"protection": {"required_status_checks": {"checks": [{"app_id": 1}]}}})]
        for rules, branch in cases:
            reads = github.RepoReads(REPO, Paths({"repos/example/repo/rules/branches/main": rules,
                                                  "repos/example/repo/branches/main": branch}))
            with self.subTest(rules=rules, branch=branch), self.assertRaises(ProviderError):
                reads.required_checks("main")


class CommitReadTests(unittest.TestCase):
    """Reads of files, comparisons and a commit's PRs, and the replies they refuse."""

    def answer(self, path, value):
        return github.RepoReads(REPO, Paths({"repos/example/repo" + path: value}))

    def test_content_is_the_files_text_at_the_ref(self):
        value = {"encoding": "base64", "content": base64.b64encode("caf\u00e9\n".encode()).decode()}
        self.assertEqual(self.answer("/contents/docs/a.md?ref=task%2Fx", value).content("docs/a.md", "task/x"),
                         "caf\u00e9\n")

    def test_content_that_is_not_a_base64_file_is_refused(self):
        folder, too_large = [{"name": "a.md"}], {"encoding": "none", "content": ""}
        for value in (folder, too_large, {"encoding": "none", "content": "YQ=="}, {"encoding": "base64"}):
            with self.subTest(value=value), self.assertRaises(ContractError):
                self.answer("/contents/docs?ref=" + A, value).content("docs", A)

    def test_merge_base_is_a_full_commit_id_or_refused(self):
        path = "/compare/" + A + "..." + B
        self.assertEqual(self.answer(path, {"merge_base_commit": {"sha": C}}).merge_base(A, B), C)
        for value in ({}, {"merge_base_commit": None}, {"merge_base_commit": {}}, ["bad"],
                      {"merge_base_commit": {"sha": "c" * 39}}, {"merge_base_commit": {"sha": "g" * 40}}):
            with self.subTest(value=value), self.assertRaises(ProviderError):
                self.answer(path, value).merge_base(A, B)

    def test_base_tip_is_the_branch_commit_or_refused(self):
        self.assertEqual(self.answer("/commits/main", {"sha": B}).base_tip("main"), B)
        for value in ({}, [{"sha": B}], {"sha": None}, {"sha": ""}, {"sha": 5}):
            with self.subTest(value=value), self.assertRaises(ProviderError):
                self.answer("/commits/main", value).base_tip("main")

    def test_pull_facts_refuse_an_unreadable_issue_reply(self):
        closed = pull_json(state="closed", closed_at="2026-12-01T00:00:00Z")
        for issue in ([{"closed_by": {"login": "person"}}], "bad", {"closed_by": "person"},
                      {"closed_by": {"login": 5}}):
            reads = github.RepoReads(REPO, Paths({"repos/example/repo/pulls/7": closed,
                                                  "repos/example/repo/issues/7": issue}))
            with self.subTest(issue=issue), self.assertRaises(ProviderError):
                reads.pull_facts(7)

    def test_commit_pulls_are_pulls_or_refused(self):
        path = "/commits/" + A + "/pulls"
        self.assertEqual([pull.number for pull in self.answer(path, [pull_json()]).commit_pulls(A)], [7])
        for value in ({}, {"message": "bad"}, [{}]):  # `{}` is not a list without PRs
            with self.subTest(value=value), self.assertRaises(ProviderError):
                self.answer(path, value).commit_pulls(A)


class GhTests(unittest.TestCase):
    def test_gh_get_returns_the_reply_of_a_successful_read(self):
        reply = subprocess.CompletedProcess(["gh"], 0, stdout='{"number": 7}', stderr="")
        with unittest.mock.patch.object(github.subprocess, "run", return_value=reply) as call:
            self.assertEqual(github.gh_get("repos/example/repo/pulls/7"), {"number": 7})
        self.assertEqual(call.call_args.args[0], ["gh", "api", "repos/example/repo/pulls/7"])

    def test_gh_get_refuses_the_error_body_of_a_failed_read(self):
        # `gh api` prints GitHub's error as valid JSON, so only the exit code tells it from an answer.
        reply = subprocess.CompletedProcess(["gh"], 1, stdout='{"message": "Not Found"}', stderr="HTTP 404")
        with unittest.mock.patch.object(github.subprocess, "run", return_value=reply):
            with self.assertRaises(ProviderError):
                github.gh_get("repos/example/repo/pulls/7")


class ConfirmTests(unittest.TestCase):
    def test_an_incomplete_merge_identity_is_refused_before_any_read(self):
        for identity in (None, {}, {"login": "codex[bot]"}, {"type": "Bot"}):
            with self.subTest(identity=identity), self.assertRaises(ContractError):
                github.confirm(github.RepoReads(REPO, Paths({})), REPO + "/pull/7", B, identity)


class AppReadTests(unittest.TestCase):
    def test_pull_for_branch_is_the_newest_pr_from_that_branch(self):
        path = "repos/example/repo/pulls?state=all&head=example:task/x&per_page=100&page=1"
        reads = github.RepoReads(REPO, Paths({path: [pull_json(number=9), pull_json(number=7)]}))
        self.assertEqual(reads.pull_for_branch("task/x").number, 9)
        self.assertIsNone(github.RepoReads(REPO, Paths({path: []})).pull_for_branch("task/x"))

    def test_comments_are_their_bodies_across_pages(self):
        replies = [{"body": "note " + str(n)} for n in range(119)] + ["bad", {"body": None}]
        get = Paths({"repos/example/repo/issues/7/comments?per_page=100&page=1": pages(replies),
                     "repos/example/repo/issues/7/comments?per_page=100&page=2": pages(replies)})
        bodies = github.RepoReads(REPO, get).comments(7)
        self.assertEqual((len(bodies), bodies[0], bodies[-1]), (121, "note 0", ""))

    def test_check_passed_needs_this_name_this_app_this_commit_and_success(self):
        mine = {"name": "codex-verification", "app": {"id": 7}, "head_sha": B, "conclusion": "success"}
        cases = ((mine, True), (dict(mine, app={"id": 8}), False), (dict(mine, head_sha=A), False),
                 (dict(mine, conclusion="failure"), False), (dict(mine, name="other"), False),
                 (dict(mine, app=None), False), ({k: v for k, v in mine.items() if k != "app"}, False),
                 ("bad", False))
        path = "repos/example/repo/commits/" + B + "/check-runs?check_name=codex-verification&per_page=100&page=1"
        for run_, passed in cases:
            with self.subTest(run=run_):
                reads = github.RepoReads(REPO, Paths({path: {"check_runs": [run_]}}))
                self.assertIs(reads.check_passed(B, "codex-verification", 7), passed)

    def test_check_passed_refuses_an_app_that_is_not_an_object(self):
        path = "repos/example/repo/commits/" + B + "/check-runs?check_name=codex-verification&per_page=100&page=1"
        for app in ("codex", ["codex"], 7, True, "", [], 0, False):
            run_ = {"name": "codex-verification", "app": app, "head_sha": B, "conclusion": "success"}
            with self.subTest(app=app), self.assertRaises(ProviderError):
                github.RepoReads(REPO, Paths({path: {"check_runs": [run_]}})).check_passed(B, "codex-verification", 7)


if __name__ == "__main__":
    unittest.main()
