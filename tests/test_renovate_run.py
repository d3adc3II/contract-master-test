"""scripts/renovate_run.py: one Renovate run per organization, dashboards only (D3S-190)."""
import contextlib
import copy
import http.client
import importlib.util
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from contract_master import github_app
from contract_master.contracts import ROOT, ProviderError

SPEC = importlib.util.spec_from_file_location("renovate_run", ROOT / "scripts/renovate_run.py")
renovate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(renovate)

TOKEN = "ghs_secret"
CONFIG = {
    "version": "1.2.3", "image": "example/renovate@sha256:" + "a" * 64,
    "app": {"slug": "bot", "app_id": 7, "key_reference": "op://vault/item/key"},
    "installations": [{"owner": "one", "installation_id": 11, "repositories": ["a", "b"], "pull_requests": ["b"]},
                      {"owner": "two", "installation_id": 22, "repositories": ["c"]}],
    "force": {"automerge": False, "dependencyDashboardApproval": True},
    "pull_request_force": {"platformCommit": "enabled"},
    "pull_request_rules": [{"matchUpdateTypes": ["major"], "dependencyDashboardApproval": True}],
}


# Renovate 45.39.2 update types other than minor and patch (lib/config/types.ts UpdateType).
HELD_UPDATE_TYPES = {"major", "pin", "digest", "pinDigest", "lockFileMaintenance", "lockfileUpdate", "rollback",
                     "bump", "replacement"}


def line(repo, msg="Repository finished", level=30, **extra):
    return json.dumps({"repository": repo, "msg": msg, "level": level, **extra})


def finished(*repos, result="done"):
    return "\n".join(line(repo, result=result) for repo in repos)


class Reset(io.BytesIO):
    """The body of a refusal whose connection drops while it is read."""

    def read(self, *_):
        raise ConnectionResetError("reset by peer")


class World:
    """GitHub and podman stand-ins; `issues` is what GitHub lists for the App in each repository."""

    def __init__(self):
        self.logs = {"one": finished("one/a"), "one-pr": finished("one/b"), "two": finished("two/c")}
        self.codes, self.raises, self.refuse, self.cleanup = {}, {}, None, 0
        self.issues = {repo: [self.dashboard(repo)] for repo in ("one/a", "one/b", "two/c")}
        self.pulls = {repo: [] for repo in self.issues}
        self.requests, self.runs, self.tokenless = [], [], None

    @staticmethod
    def dashboard(repo, title="Dependency Dashboard"):
        return {"title": title, "html_url": "https://github.com/" + repo + "/issues/1", "number": 1}

    def http(self, method, path, body=None, auth=None):
        self.requests.append((method, path, body, auth))
        if method == "POST":
            installation = path.split("/")[3]
            if installation == str(self.refuse):
                raise ProviderError("GitHub write failed (404): Not Found")
            return {"token": None if installation == str(self.tokenless) else TOKEN}
        repo, kind = path.split("/repos/")[1].split("?")[0].rsplit("/", 1)
        answer = (self.issues if kind == "issues" else self.pulls)[repo]
        if isinstance(answer, Exception):
            raise answer
        if kind == "pulls":
            page = int(path.split("&page=")[1])
            return answer[(page - 1) * 100:page * 100]
        return answer

    @staticmethod
    def pull(repo, number, ref, login="bot[bot]"):
        return {"html_url": "https://github.com/" + repo + "/pull/" + str(number), "number": number,
                "head": {"ref": ref}, "user": {"login": login}}

    def open_pull(self, repo, number, ref, login="bot[bot]"):
        """An open pull request: GitHub lists it under /pulls and, as an issue, under /issues."""
        self.pulls[repo].append(self.pull(repo, number, ref, login))
        if login == "bot[bot]":
            self.issues[repo].append({"title": "Update x", "html_url": "https://github.com/" + repo + "/pull/"
                                      + str(number), "number": number, "pull_request": {}})

    def podman(self, argv, **options):
        self.runs.append((argv, options))
        if argv[1] == "rm":
            if isinstance(self.cleanup, Exception):
                raise self.cleanup
            result = subprocess.CompletedProcess(argv, self.cleanup, "", "")
            if options.get("check"):
                result.check_returncode()
            return result
        owner = argv[argv.index("--name") + 1].rsplit("renovate-", 1)[1]
        if owner in self.raises:
            raise self.raises[owner]
        return subprocess.CompletedProcess(argv, self.codes.get(owner, 0), self.logs[owner], "")


class RenovateRunTests(unittest.TestCase):
    def setUp(self):
        self.world = World()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.logs = Path(temp.name) / "renovate"

    def run_all(self, live=True, config=CONFIG, pull_requests=True):
        return renovate.run_all(config, live, self.logs, pull_requests=pull_requests, http=self.world.http,
                                run=self.world.podman,
                                key_reader=lambda reference: b"key", signer=lambda data, key: b"signature")

    def settings(self, index=0):
        return json.loads(self.world.runs[index][1]["env"]["RENOVATE_CONFIG"])

    def named(self, name):
        return next(json.loads(options["env"]["RENOVATE_CONFIG"]) for argv, options in self.world.runs
                    if argv[1] == "run" and argv[argv.index("--name") + 1] == name)

    def token_bodies(self, installation_id):
        return [body for method, path, body, _ in self.world.requests
                if method == "POST" and "/" + str(installation_id) + "/" in path]

    def problems(self, report, repo):
        return " ".join(report["repositories"][repo]["problems"])

    def test_every_repository_with_a_dashboard_is_a_success(self):
        report = self.run_all()
        self.assertTrue(report["ok"], report)
        self.assertEqual(sorted(report["repositories"]), ["one/a", "one/b", "two/c"])
        self.assertEqual(report["repositories"]["two/c"]["dashboard"], "https://github.com/two/c/issues/1")

    def test_token_covers_only_the_listed_repositories_and_cannot_write_code_or_pull_requests(self):
        self.run_all()
        body = next(body for method, path, body, _ in self.world.requests if "/22/" in path)
        self.assertEqual(body["repositories"], ["c"])
        self.assertEqual({name for name, level in body["permissions"].items() if level == "write"}, {"issues"})

    def test_without_live_the_token_writes_nothing_and_renovate_dry_runs(self):
        self.world.issues = {repo: [] for repo in self.world.issues}
        report = self.run_all(live=False)
        body = next(body for method, _, body, _ in self.world.requests if method == "POST")
        self.assertNotIn("write", body["permissions"].values())
        self.assertEqual(self.settings()["dryRun"], "full")
        self.assertTrue(report["ok"], report)

    def test_live_run_is_not_a_dry_run_and_never_onboards(self):
        self.run_all()
        settings = self.settings()
        self.assertNotIn("dryRun", settings)
        self.assertIs(settings["onboarding"], False)
        self.assertEqual(settings["requireConfig"], "required")
        self.assertEqual(settings["repositories"], ["one/a"])
        self.assertEqual(settings["force"], CONFIG["force"])

    def test_renovate_is_told_exactly_this(self):
        common = {"platform": "github", "onboarding": False, "requireConfig": "required", "exitCodeForErrors": True}
        dashboard = {**common, "repositories": ["one/a"], "force": CONFIG["force"]}
        opening = {**common, "repositories": ["one/b"], "force": {"automerge": False, "platformCommit": "enabled"},
                   "packageRules": CONFIG["pull_request_rules"]}
        for live, extra in ((True, {}), (False, {"dryRun": "full"})):
            with self.subTest(live=live):
                self.world.runs = []
                self.run_all(live)
                self.assertEqual(self.named("renovate-one"), {**dashboard, **extra})
                self.assertEqual(self.named("renovate-one-pr"), {**opening, **extra})

    def test_pull_request_repositories_run_in_their_own_container(self):
        self.assertTrue(self.run_all()["ok"])
        names = [argv[argv.index("--name") + 1] for argv, _ in self.world.runs]
        self.assertEqual(names, ["renovate-one", "renovate-one-pr", "renovate-two"])
        self.assertEqual([self.settings(index)["repositories"] for index in range(3)],
                         [["one/a"], ["one/b"], ["two/c"]])
        self.assertTrue((self.logs / "one-pr.log").exists())

    def test_pull_request_token_writes_code_only_for_those_repositories_when_live(self):
        self.run_all()
        writes = {tuple(body["repositories"]): {name for name, level in body["permissions"].items()
                                                if level == "write"} for body in self.token_bodies(11)}
        self.assertEqual(writes, {("a",): {"issues"}, ("b",): {"contents", "pull_requests", "statuses", "issues"}})

    def test_only_pull_request_tokens_may_set_commit_statuses(self):
        # Renovate sets a status on every branch it creates; a refused status ends the repository as
        # "repository-changed" (live run 2026-12-19). Dashboard tokens never need it.
        for live, level in ((True, "write"), (False, "read")):
            with self.subTest(live=live):
                self.world.requests = []
                self.run_all(live)
                levels = {tuple(body["repositories"]): body["permissions"].get("statuses")
                          for body in self.token_bodies(11) + self.token_bodies(22)}
                self.assertEqual(levels, {("a",): None, ("b",): level, ("c",): None})

    def test_dry_run_tokens_are_read_only_for_pull_request_repositories_too(self):
        self.run_all(live=False)
        bodies = self.token_bodies(11) + self.token_bodies(22)
        self.assertEqual(len(bodies), 3)
        self.assertFalse([body for body in bodies if "write" in body["permissions"].values()])

    def test_pull_request_run_forces_its_own_settings(self):
        self.run_all()
        self.assertEqual(self.named("renovate-one-pr")["force"], {"automerge": False, "platformCommit": "enabled"})
        self.assertEqual(self.named("renovate-one")["force"], CONFIG["force"])
        self.assertEqual(self.named("renovate-two")["force"], CONFIG["force"])

    def test_pull_request_rules_are_ordinary_settings_so_security_rules_survive(self):
        self.run_all()
        self.assertEqual(self.named("renovate-one-pr")["packageRules"], CONFIG["pull_request_rules"])
        self.assertNotIn("packageRules", self.named("renovate-one-pr")["force"])
        self.assertNotIn("packageRules", self.named("renovate-one"))
        self.assertNotIn("packageRules", self.named("renovate-two"))

    def test_without_any_rules_renovate_is_told_of_none(self):
        self.run_all(config={**CONFIG, "pull_request_rules": []})
        self.assertNotIn("packageRules", self.named("renovate-one-pr"))

    def test_without_the_flag_every_repository_stays_dashboard_only(self):
        self.world.logs["one"] = finished("one/a", "one/b")
        for live in (True, False):
            with self.subTest(live=live):
                self.world.runs, self.world.requests = [], []
                report = self.run_all(live, pull_requests=False)
                self.assertTrue(report["ok"], report)
                names = [argv[argv.index("--name") + 1] for argv, _ in self.world.runs]
                self.assertEqual(names, ["renovate-one", "renovate-two"])
                self.assertEqual(self.settings()["repositories"], ["one/a", "one/b"])
                self.assertEqual(self.settings()["force"], CONFIG["force"])
                self.assertNotIn("packageRules", self.settings())
                for body in self.token_bodies(11):
                    self.assertEqual(body["permissions"]["contents"], "read")
                    self.assertEqual(body["permissions"]["pull_requests"], "read")
                    self.assertNotIn("statuses", body["permissions"])
                self.assertFalse([path for method, path, _, _ in self.world.requests if "/pulls" in path])

    def test_without_the_flag_an_app_pull_request_is_a_problem_everywhere(self):
        self.world.logs["one"] = finished("one/a", "one/b")
        self.world.open_pull("one/b", 5, "renovate/weekly-minor-and-patch-updates")
        report = self.run_all(pull_requests=False)
        self.assertFalse(report["ok"])
        self.assertIn("https://github.com/one/b/pull/5", self.problems(report, "one/b"))

    def test_stray_pull_request_repository_is_refused_without_the_flag_too(self):
        config = copy.deepcopy(CONFIG)
        config["installations"][0]["pull_requests"] = ["z"]
        report = self.run_all(config=config, pull_requests=False)
        self.assertIn("one/z", " ".join(report["errors"]))
        self.assertEqual(self.token_bodies(11), [])

    def test_pull_request_repository_outside_the_installation_is_refused(self):
        config = copy.deepcopy(CONFIG)
        config["installations"][0]["pull_requests"] = ["z"]
        report = self.run_all(config=config)
        self.assertFalse(report["ok"])
        self.assertIn("one/z", " ".join(report["errors"]))
        self.assertEqual(self.token_bodies(11), [])
        self.assertEqual([argv for argv, _ in self.world.runs if "renovate-two" not in argv], [])
        self.assertIn("did not finish", self.problems(report, "one/a"))
        self.assertEqual(report["repositories"]["two/c"]["problems"], [])

    def test_log_level_can_be_raised_for_a_proof_run(self):
        for raised, level in (("debug", "debug"), (None, "info")):
            with self.subTest(level=level), mock.patch.dict(os.environ):
                os.environ.pop("RENOVATE_RUN_LOG_LEVEL", None)
                if raised:
                    os.environ["RENOVATE_RUN_LOG_LEVEL"] = raised
                self.world.runs = []
                self.run_all()
                self.assertEqual({options["env"]["LOG_LEVEL"] for _, options in self.world.runs}, {level})

    def test_token_is_never_an_argument_and_never_in_the_saved_log(self):
        self.world.logs["one"] += "\n" + line("one/a", msg="url " + TOKEN)
        self.run_all()
        argv, options = self.world.runs[0]
        self.assertNotIn(TOKEN, " ".join(argv))
        self.assertEqual(options["env"]["RENOVATE_TOKEN"], TOKEN)
        saved = self.logs / "one.log"
        self.assertIn("Repository finished", saved.read_text())
        self.assertNotIn(TOKEN, saved.read_text())
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)

    def test_token_is_never_in_the_report(self):
        outside = json.dumps({"msg": "Initialization error", "level": 60, "errorMessage": "bad " + TOKEN})
        output = "\n".join([finished("one/b"), line("one/a", result="failed " + TOKEN), outside,
                            line("one/a", "error " + TOKEN, 50), line("one/a", "warning " + TOKEN, 40)])
        timeout = subprocess.TimeoutExpired("podman", 1, output=output.encode())
        for name, raises in (("finished", {}), ("timed out", {"one": timeout})):
            with self.subTest(name):
                self.world.logs["one"], self.world.raises = output, raises
                report = self.run_all()
                self.assertNotIn(TOKEN, json.dumps(report))
                self.assertIn("error ***", self.problems(report, "one/a"))
                self.assertEqual(report["repositories"]["one/a"]["warnings"], ["warning ***"])
                self.assertIn("one: Initialization error: bad ***", report["errors"])

    def test_container_gets_no_host_files(self):
        self.run_all()
        argv = self.world.runs[0][0]
        self.assertFalse([arg for arg in argv if arg.startswith(("-v", "--volume", "--mount", "--privileged"))])
        self.assertEqual(argv[-1], CONFIG["image"])

    def test_every_container_is_removed_unprivileged_and_limited_in_time(self):
        self.run_all()
        self.assertEqual(len(self.world.runs), 3)
        for argv, options in self.world.runs:
            for flag in ("--rm", "--cgroups=disabled", "--cap-drop=all", "--security-opt=no-new-privileges"):
                self.assertIn(flag, argv)
            self.assertEqual(options["timeout"], renovate.TIMEOUT_SECONDS)
        self.assertLess(renovate.TIMEOUT_SECONDS, 3600)  # the token must outlive the run

    def test_a_new_log_replaces_a_readable_old_one(self):
        self.logs.mkdir()
        (self.logs / "one.log").write_text("old")
        (self.logs / "one.log").chmod(0o644)
        self.run_all()
        self.assertNotIn("old", (self.logs / "one.log").read_text())
        self.assertEqual(stat.S_IMODE((self.logs / "one.log").stat().st_mode), 0o600)

    def test_repository_without_a_config_is_skipped_not_failed(self):
        self.world.logs["two"] = finished("two/c", result="disabled-no-config")
        self.world.issues["two/c"] = []
        report = self.run_all()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["repositories"]["two/c"]["result"], "disabled-no-config")

    def test_repository_that_never_finished_fails(self):
        self.world.logs["one-pr"] = ""
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("did not finish", self.problems(report, "one/b"))
        self.assertEqual(report["repositories"]["one/a"]["problems"], [])

    def test_other_result_than_done_fails(self):
        self.world.logs["two"] = finished("two/c", result="config-validation")
        self.assertIn("config-validation", self.problems(self.run_all(), "two/c"))

    def test_missing_dashboard_fails_a_live_run(self):
        self.world.issues["one/a"] = [World.dashboard("one/a", title="Something else")]
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("no open Dependency Dashboard", self.problems(report, "one/a"))

    def test_a_pull_request_named_like_the_dashboard_is_not_the_dashboard(self):
        self.world.issues["one/b"] = [{**World.dashboard("one/b"), "pull_request": {}}]
        report = self.run_all()
        self.assertIsNone(report["repositories"]["one/b"]["dashboard"])
        self.assertIn("no open Dependency Dashboard", self.problems(report, "one/b"))

    def test_open_pull_request_by_the_app_fails_even_in_a_dry_run(self):
        self.world.issues["two/c"].append({"title": "Update x", "html_url": "https://github.com/two/c/pull/9",
                                           "number": 9, "pull_request": {}})
        for live in (True, False):
            with self.subTest(live=live):
                report = self.run_all(live)
                self.assertFalse(report["ok"])
                self.assertIn("https://github.com/two/c/pull/9", self.problems(report, "two/c"))

    def test_renovate_branch_pull_request_is_fine_in_a_pull_request_repository(self):
        self.world.open_pull("one/b", 5, "renovate/weekly-minor-and-patch-updates")
        report = self.run_all()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["repositories"]["one/b"]["problems"], [])

    def test_other_branch_pull_request_fails_in_a_pull_request_repository(self):
        self.world.open_pull("one/b", 5, "fix/x")
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("https://github.com/one/b/pull/5", self.problems(report, "one/b"))

    def test_someone_elses_pull_request_is_not_judged(self):
        self.world.open_pull("one/b", 6, "fix/x", login="person")
        self.assertTrue(self.run_all()["ok"])

    def test_pull_request_in_a_dashboard_repository_of_the_same_organization_still_fails(self):
        self.world.open_pull("one/a", 7, "renovate/weekly-minor-and-patch-updates")
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("https://github.com/one/a/pull/7", self.problems(report, "one/a"))

    def test_unreadable_pull_requests_fail_that_repository(self):
        self.world.pulls["one/b"] = ProviderError("GitHub read failed (502)")
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("could not read its pull requests", self.problems(report, "one/b"))
        self.assertEqual(report["repositories"]["one/a"]["problems"], [])

    def test_pull_requests_are_read_only_where_they_may_open(self):
        self.run_all()
        read = [path for method, path, _, _ in self.world.requests if method == "GET" and "/pulls" in path]
        self.assertEqual(read, ["/repos/one/b/pulls?state=open&per_page=100&page=1"])

    def test_app_pull_request_behind_a_full_page_of_other_pull_requests_is_still_judged(self):
        self.world.pulls["one/b"] = [World.pull("one/b", number, "feature", "person") for number in range(100)]
        self.world.open_pull("one/b", 100, "fix/x")
        report = self.run_all()
        self.assertIn("https://github.com/one/b/pull/100", self.problems(report, "one/b"))

    def test_too_many_open_pull_requests_fail_that_repository(self):
        self.world.pulls["one/b"] = [World.pull("one/b", number, "feature", "person")
                                     for number in range(renovate.MAX_PULL_PAGES * 100 + 1)]
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("could not read its pull requests on GitHub: more than 1000 open pull requests",
                      self.problems(report, "one/b"))

    def test_an_error_without_a_text_is_named_by_its_type(self):
        self.world.issues["one/a"], self.world.pulls["one/b"] = ProviderError(), ProviderError()
        report = self.run_all()
        self.assertIn("could not read its issues on GitHub: ProviderError", self.problems(report, "one/a"))
        self.assertIn("could not read its pull requests on GitHub: ProviderError", self.problems(report, "one/b"))

    def test_logged_error_fails_and_warning_is_only_reported(self):
        self.world.logs["one"] += "\n" + line("one/a", "lookup broke", 50)
        self.world.logs["one-pr"] += "\n" + line("one/b", "slow", 40)
        report = self.run_all()
        self.assertIn("lookup broke", self.problems(report, "one/a"))
        self.assertEqual(report["repositories"]["one/b"]["problems"], [])
        self.assertEqual(report["repositories"]["one/b"]["warnings"], ["slow"])

    def test_failed_exit_is_reported_even_when_every_repository_finished(self):
        self.world.codes["one"] = 3
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("exit 3", " ".join(report["errors"]))

    def test_error_outside_a_repository_names_its_cause(self):
        self.world.logs["one"] = json.dumps({"msg": "Initialization error", "level": 60,
                                             "errorMessage": "Authentication failure"})
        self.assertIn("one: Initialization error: Authentication failure", self.run_all()["errors"])

    def test_outside_a_repository_an_error_counts_and_a_warning_does_not(self):
        for level, errors in ((50, ["two: x"]), (40, [])):
            with self.subTest(level=level):
                self.world.logs["two"] = finished("two/c") + "\n" + json.dumps({"msg": "x", "level": level})
                self.assertEqual(self.run_all()["errors"], errors)

    def test_a_log_line_without_a_level_is_not_an_error(self):
        self.world.logs["two"] = finished("two/c") + "\n" + json.dumps({"repository": "two/c", "msg": "x"})
        self.assertEqual(self.run_all()["repositories"]["two/c"]["problems"], [])

    def test_without_a_token_nothing_runs_and_github_is_not_read(self):
        for refuse, tokenless, why in ((11, None, "404"), (None, 11, "GitHub did not return an installation token")):
            with self.subTest(why=why):
                self.world.refuse, self.world.tokenless = refuse, tokenless
                self.world.requests, self.world.runs = [], []
                report = self.run_all()
                self.assertEqual([error.split(": ")[0] for error in report["errors"]], ["one", "one-pr"])
                self.assertIn(why, report["errors"][0])
                self.assertEqual([argv[argv.index("--name") + 1] for argv, _ in self.world.runs], ["renovate-two"])
                self.assertEqual([path for method, path, _, _ in self.world.requests
                                  if method == "GET" and "/one/" in path], [])
                self.assertIn("no installation token", self.problems(report, "one/a"))
                self.assertEqual(report["repositories"]["two/c"]["problems"], [])

    def test_one_organization_failing_does_not_stop_the_other(self):
        self.world.refuse = 11
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("one: ", report["errors"][0])
        self.assertEqual(report["repositories"]["two/c"]["problems"], [])
        self.assertIn("did not finish", self.problems(report, "one/a"))

    def answering(self, method, part, refusal=None, **response):
        """The stand-in GitHub, except that requests with `part` in their path really go through `github_app.http`."""
        def http(asked, path, body=None, auth=None):
            if (asked, part in path) != (method, True):
                return self.world.http(asked, path, body, auth)
            with mock.patch("urllib.request.urlopen") as urlopen:
                urlopen.side_effect = refusal
                urlopen.return_value.__enter__.return_value.read.configure_mock(**response)
                return github_app.http(asked, path, body, auth)
        return renovate.run_all(CONFIG, True, self.logs, pull_requests=True, http=http, run=self.world.podman,
                                key_reader=lambda reference: b"key", signer=lambda data, key: b"signature")

    UNREADABLE_ANSWERS = {"not JSON": {"return_value": b"<html>" + TOKEN.encode()},
                          "not text": {"return_value": b"\xff\xfe\xfa"},
                          "not an object": {"return_value": json.dumps([TOKEN]).encode()},
                          "cut off": {"side_effect": http.client.IncompleteRead(TOKEN.encode())},
                          "refused, then cut off": {"refusal": urllib.error.HTTPError("url", 502, "Bad Gateway", {},
                                                                                      Reset())}}

    def test_an_unreadable_token_answer_fails_only_that_organization(self):
        quoted = {"error that quotes the answer": {"side_effect": ValueError("bad answer: " + TOKEN)}}
        for name, response in {**self.UNREADABLE_ANSWERS, **quoted}.items():
            with self.subTest(name):
                self.world.runs = []
                report = self.answering("POST", "/11/", **response)
                self.assertFalse(report["ok"])
                self.assertEqual([error.split(": ")[0] for error in report["errors"]], ["one", "one-pr"])
                self.assertIn("could not read GitHub's answer to the token request", report["errors"][0])
                self.assertNotIn(TOKEN, json.dumps(report))
                self.assertIn("did not finish", self.problems(report, "one/a"))
                self.assertEqual(report["repositories"]["two/c"]["problems"], [])
                self.assertEqual([argv[argv.index("--name") + 1] for argv, _ in self.world.runs], ["renovate-two"])

    def test_an_unreadable_answer_about_a_repository_fails_only_that_repository(self):
        for part, repo, what in (("/one/a/issues", "one/a", "issues"), ("/one/b/pulls", "one/b", "pull requests")):
            for name, response in self.UNREADABLE_ANSWERS.items():
                with self.subTest(name, part=part):
                    report = self.answering("GET", part, **response)
                    self.assertIn("could not read its " + what, self.problems(report, repo))
                    self.assertNotIn(TOKEN, json.dumps(report))
                    failed = [name for name, row in report["repositories"].items() if row["problems"]]
                    self.assertEqual(failed, [repo])

    def test_a_refused_token_keeps_githubs_reason(self):
        self.world.refuse = 11
        self.assertIn("one: GitHub write failed (404): Not Found", self.run_all()["errors"])

    def test_timeout_removes_the_container_and_keeps_the_partial_log(self):
        self.world.raises["one"] = subprocess.TimeoutExpired("podman", 1, output=finished("one/a").encode())
        report = self.run_all()
        self.assertIn("timed out", report["errors"][0])
        name = self.world.runs[0][0][self.world.runs[0][0].index("--name") + 1]
        self.assertIn(["podman", "rm", "--force", name], [argv for argv, _ in self.world.runs])
        self.assertIn("Repository finished", (self.logs / "one.log").read_text())
        self.assertTrue(report["repositories"]["two/c"]["dashboard"])

    def test_failed_cleanup_is_reported_beside_the_timeout_and_the_partial_log(self):
        for cleanup in (subprocess.TimeoutExpired("podman", 60), OSError("no podman"), 125):
            with self.subTest(cleanup=cleanup):
                self.world.cleanup = cleanup
                self.world.raises["one"] = subprocess.TimeoutExpired("podman", 1, output=finished("one/a").encode())
                report = self.run_all()
                self.assertIn("timed out", report["errors"][0])
                self.assertIn("renovate-one may still be running", report["errors"][1])
                self.assertEqual(report["repositories"]["one/a"]["problems"], [])
                self.assertIn("Repository finished", (self.logs / "one.log").read_text())

    def test_unreadable_github_answer_is_a_failure_for_that_repository(self):
        del self.world.issues["one/a"]
        report = self.run_all()
        self.assertFalse(report["ok"])
        self.assertIn("could not read", self.problems(report, "one/a"))
        self.assertEqual(report["repositories"]["one/b"]["problems"], [])

    def test_main_prints_the_report_and_exits_by_result(self):
        for ok, code in ((True, 0), (False, 1)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                result = renovate.main(["--live"], runner=lambda config, live, logs, pull_requests:
                                       {"ok": ok, "live": live, "pull_requests": pull_requests})
            self.assertEqual(result, code)
            self.assertEqual(json.loads(out.getvalue()), {"ok": ok, "live": True, "pull_requests": False})

    def test_main_opens_pull_requests_only_with_the_flag(self):
        seen = []
        with contextlib.redirect_stdout(io.StringIO()):
            renovate.main(["--live", "--pull-requests"],
                          runner=lambda config, live, logs, pull_requests: seen.append(pull_requests) or {"ok": True})
        self.assertEqual(seen, [True])


class RenovateRunnerConfigTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / "config/renovate-runner.json").read_text())
        self.registry = json.loads((ROOT / "config/registry.json").read_text())["repositories"]

    def test_runs_exactly_the_repositories_whose_tasks_may_add_a_renovate_config(self):
        listed = {entry["owner"] + "/" + name for entry in self.config["installations"]
                  for name in entry["repositories"]}
        scoped = {repo for repo, policy in self.registry.items() if "renovate.json" in policy["allowed_scope"]}
        self.assertEqual(listed, scoped)

    def test_app_is_neither_the_pull_request_nor_the_merge_app(self):
        others = {app["app_id"] for policy in self.registry.values() for app in policy["github_apps"].values()}
        self.assertNotIn(self.config["app"]["app_id"], others)
        self.assertTrue(self.config["app"]["key_reference"].startswith("op://"))

    def test_image_is_pinned_by_digest(self):
        self.assertRegex(self.config["image"], r"@sha256:[0-9a-f]{64}$")

    def test_pull_request_repositories_have_an_enabled_dependency_review(self):
        opened = set()
        for entry in self.config["installations"]:
            for name in entry.get("pull_requests", []):
                self.assertIn(name, entry["repositories"])
                repo = entry["owner"] + "/" + name
                self.assertIs(self.registry[repo]["dependency_review"]["enabled"], True, repo)
                opened.add(repo)
        self.assertEqual(opened, {"d3hl/subscription-tracker", "d3-corp/corp-integrated-dashboard"})

    def test_pull_request_settings_keep_everything_but_patch_and_minor_behind_approval(self):
        force = self.config["pull_request_force"]
        self.assertEqual(force["platformCommit"], "enabled")
        self.assertEqual(force["enabledManagers"], ["npm"])
        self.assertNotIn("dependencyDashboardApproval", force)
        self.assertNotIn("automerge", force)
        # Forced packageRules would replace the rules Renovate generates for vulnerability alerts.
        self.assertNotIn("packageRules", force)
        rules = self.config["pull_request_rules"]
        self.assertEqual(set(rules[0]["matchUpdateTypes"]), HELD_UPDATE_TYPES)
        self.assertIs(rules[0]["dependencyDashboardApproval"], True)
        self.assertIn({"matchUpdateTypes": ["major"], "minimumReleaseAge": "30 days"}, rules)
        self.assertEqual(rules[-1], {"matchUpdateTypes": ["minor", "patch"],
                                     "groupName": "weekly minor and patch updates",
                                     "dependencyDashboardApproval": False})

    def test_forced_settings_hold_for_security_updates_too(self):
        for settings in (self.config["force"], self.config["force"]["vulnerabilityAlerts"]):
            self.assertIs(settings["automerge"], False)
            self.assertIs(settings["dependencyDashboardApproval"], True)


if __name__ == "__main__":
    unittest.main()
