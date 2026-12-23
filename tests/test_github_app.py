import base64
import http.client
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from contract_master import github_app
from contract_master.contracts import ContractError, ProviderError

KEY = b"-----BEGIN PRIVATE KEY-----\nnot-a-real-key\n-----END PRIVATE KEY-----\n"
POLICY = {"url": "https://github.com/example/repo", "merge_identity": {"login": "codex[bot]", "type": "Bot"},
          "github_apps": {
              "pr": {"slug": "orca", "app_id": 1, "installation_id": 11, "key_reference": "op://v/pr/key"},
              "merge": {"slug": "codex", "app_id": 2, "installation_id": 22, "key_reference": "op://v/codex/key"}}}


def decode(part):
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


class Transport:
    def __init__(self, token="ghs_secret"):
        self.calls, self.token = [], token

    def __call__(self, method, path, body=None, auth=None):
        self.calls.append((method, path, body, auth))
        if path.endswith("/access_tokens"):
            return {"token": self.token}
        return [] if method == "GET" and "/comments" in path else {}


def app(role="merge", transport=None):
    return github_app.RepoApp(POLICY, role, transport=transport or Transport(), key_reader=lambda ref: KEY,
                              signer=lambda data, key: b"signature")


class HttpTests(unittest.TestCase):
    """`github_app.http` with only the network replaced. The manager keeps its state and retries after a
    ProviderError; anything else ends a coordinator command in a traceback."""

    def ask(self, method="GET", refusal=None, **response):
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.side_effect = refusal
            urlopen.return_value.__enter__.return_value.read.configure_mock(**response)
            return github_app.http(method, "/repos/example/repo/pulls/7", None, "token ghs_secret")

    def refused(self, status, read):
        body = io.BytesIO()
        body.read = read
        with self.assertRaises(github_app.GitHubWriteError) as caught:
            self.ask("PUT", refusal=urllib.error.HTTPError("url", status, "Method Not Allowed", {}, body))
        self.assertEqual(caught.exception.status, status)
        return str(caught.exception)

    def test_a_readable_answer_is_its_json_and_an_empty_one_an_empty_object(self):
        self.assertEqual(self.ask(return_value=b'{"number": 7}'), {"number": 7})
        self.assertEqual(self.ask(return_value=b"[]"), [])
        self.assertEqual(self.ask(return_value=b""), {})

    def test_a_write_sends_its_body_as_json_and_a_read_sends_none(self):
        for body, data, kind in (({"a": 1}, b'{"a": 1}', "application/json"), ({}, b"{}", "application/json"),
                                 (None, None, None)):
            with self.subTest(body=body), mock.patch("urllib.request.urlopen") as urlopen:
                urlopen.return_value.__enter__.return_value.read.return_value = b""
                github_app.http("PUT", "/x", body, "token t")
                request = urlopen.call_args[0][0]
                self.assertEqual((request.data, request.get_header("Content-type")), (data, kind))
                self.assertEqual((request.get_method(), request.full_url), ("PUT", "https://api.github.com/x"))
                self.assertEqual(request.get_header("Authorization"), "token t")

    def test_an_unreadable_answer_is_a_provider_error_that_quotes_nothing(self):
        for name, response in (("not JSON", {"return_value": b"<html>ghs_secret"}),
                               ("half an object", {"return_value": b'{"token": "ghs_secret'}),
                               ("not text", {"return_value": b"\xff\xfe\xfa"}),
                               ("cut off", {"side_effect": http.client.IncompleteRead(b"ghs_secret")}),
                               ("reset", {"side_effect": ConnectionResetError("ghs_secret")}),
                               ("no HTTP answer", {"refusal": http.client.BadStatusLine("ghs_secret")}),
                               ("no connection", {"refusal": urllib.error.URLError("ghs_secret")})):
            with self.subTest(name):
                with self.assertRaises(ProviderError) as caught:
                    self.ask(**response)
                self.assertNotIsInstance(caught.exception, github_app.GitHubWriteError)
                self.assertNotIn("ghs_secret", str(caught.exception))
                self.assertIn("GitHub", str(caught.exception))

    def test_a_refusal_gives_githubs_reason(self):
        self.assertEqual(self.refused(405, lambda *_: b'{"message": "Required status check is expected"}'),
                         "GitHub write failed (405): Required status check is expected")

    def test_a_refusal_keeps_its_status_when_its_reason_is_unreadable(self):
        # The merge routine decides by the status: 405, 409 and 422 are read again, anything else ends the run.
        def fail(error):
            def read(*_):
                raise error
            return read
        for name, read in (("not JSON", lambda *_: b"<html>"), ("a list", lambda *_: b"[]"), ("empty", lambda *_: b""),
                           ("no message", lambda *_: b"{}"), ("empty message", lambda *_: b'{"message": ""}'),
                           ("not a text", lambda *_: b'{"message": ["x"]}'),
                           ("cut off", fail(http.client.IncompleteRead(b"{"))),
                           ("reset", fail(ConnectionResetError())), ("timed out", fail(TimeoutError()))):
            with self.subTest(name):
                self.assertEqual(self.refused(405, read), "GitHub write failed (405): Method Not Allowed")


class GitHubAppTests(unittest.TestCase):
    def test_jwt_claims_stay_inside_github_limits(self):
        header, claims, signature = github_app.jwt(5511451, KEY, now=1000, signer=lambda d, k: b"sig").split(".")
        self.assertEqual(decode(header), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(decode(claims), {"iat": 940, "exp": 1540, "iss": "5511451"})
        self.assertLessEqual(decode(claims)["exp"] - 1000, 600)

    @unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
    def test_openssl_signature_verifies_and_key_never_touches_disk(self):
        key = subprocess.run(["openssl", "genrsa", "2048"], capture_output=True, check=True).stdout
        if not key.startswith(b"-----BEGIN"):
            key = subprocess.run(["openssl", "genpkey", "-algorithm", "RSA"], capture_output=True, check=True).stdout
        signature = github_app.sign(b"payload", key)
        with tempfile.TemporaryDirectory() as temp:
            public = Path(temp) / "public.pem"
            subprocess.run(["openssl", "rsa", "-pubout", "-out", str(public)], input=key, capture_output=True,
                           check=True)
            (Path(temp) / "sig").write_bytes(signature)
            verify = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(public), "-signature",
                                     str(Path(temp) / "sig")], input=b"payload", capture_output=True)
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

    def test_token_request_is_narrowed_per_role(self):
        for role in ("pr", "merge"):
            transport = Transport()
            repo_app = app(role, transport)
            repo_app.get("repos/example/repo/pulls/3")
            repo_app.get("repos/example/repo/pulls/4")
            method, path, body, auth = transport.calls[0]
            installation = POLICY["github_apps"][role]["installation_id"]
            self.assertEqual((method, path), ("POST", "/app/installations/" + str(installation) + "/access_tokens"))
            self.assertTrue(auth.startswith("Bearer "))
            self.assertEqual(body, {"repositories": ["repo"], "permissions": github_app.PERMISSIONS[role]})
            self.assertEqual(len([c for c in transport.calls if c[1].endswith("/access_tokens")]), 1)
            self.assertEqual(transport.calls[1][3], "token ghs_secret")
        self.assertNotIn("checks", github_app.PERMISSIONS["pr"])

    def test_a_token_answer_without_a_token_is_refused(self):
        for answer in ({}, {"token": None}, ["ghs_secret"], "ghs_secret"):
            with self.subTest(answer=answer):
                with self.assertRaises(ProviderError) as caught:
                    app("merge", lambda *_: answer).token()
                self.assertEqual(str(caught.exception), "GitHub did not return an installation token")

    def test_reads_use_the_app_token_through_the_read_module(self):
        transport = Transport()
        repo_app = app("merge", transport)
        self.assertEqual(repo_app.reads.name, "example/repo")
        self.assertEqual(repo_app.reads.comments(7), [])
        self.assertEqual(transport.calls[-1],
                         ("GET", "/repos/example/repo/issues/7/comments?per_page=100&page=1", None, "token ghs_secret"))
        for name in ("pull", "find_pull", "reviews", "check_runs", "issue_comments"):
            self.assertFalse(hasattr(repo_app, name), name)

    def test_merge_and_approve_pin_the_exact_commit(self):
        transport = Transport()
        repo_app = app("merge", transport)
        repo_app.approve(7, "b" * 40, "ok")
        repo_app.merge(7, "b" * 40)
        repo_app.create_check("b" * 40, "summary")
        approve, merge, check = transport.calls[1:]
        self.assertEqual(approve[2]["commit_id"], "b" * 40)
        self.assertEqual((merge[0], merge[1], merge[2]["sha"]), ("PUT", "/repos/example/repo/pulls/7/merge", "b" * 40))
        self.assertEqual((check[2]["name"], check[2]["head_sha"]), ("codex-verification", "b" * 40))
        self.assertEqual(check[2]["output"]["title"], "Independent verification (Antigravity) passed")

    def test_legacy_verifier_check_keeps_name_and_credits_codex(self):
        transport = Transport()
        app("merge", transport).create_check("b" * 40, "summary", author="codex")
        check = transport.calls[-1][2]
        self.assertEqual(check["name"], "codex-verification")
        self.assertEqual(check["output"]["title"], "Independent verification (Codex) passed")

    def test_errors_never_leak_key_or_token(self):
        def failing(method, path, body=None, auth=None):
            if path.endswith("/access_tokens"):
                return {"token": "ghs_secret"}
            raise github_app.GitHubWriteError(422, "Validation Failed")
        with self.assertRaises(github_app.GitHubWriteError) as caught:
            app("merge", failing).merge(1, "b" * 40)
        self.assertEqual(caught.exception.status, 422)
        for secret in ("ghs_secret", KEY.decode()):
            self.assertNotIn(secret, str(caught.exception))
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("op")):
            with self.assertRaises(ProviderError) as missing:
                github_app.read_key("op://v/item/key")
        self.assertNotIn("op://v/item/key", str(missing.exception))

    def test_op_token_file_reaches_only_op_environment(self):
        ok = subprocess.CompletedProcess([], 0, KEY, b"")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "token"
            path.write_text("ops_secret\n")
            path.chmod(0o600)
            env = {"CONTRACT_MASTER_OP_TOKEN_FILE": str(path)}
            with mock.patch.dict("os.environ", env, clear=True), \
                    mock.patch("subprocess.run", return_value=ok) as run:
                self.assertEqual(github_app.read_key("op://v/item/key"), KEY)
            self.assertEqual(run.call_args[0][0], ["op", "read", "op://v/item/key"])
            self.assertEqual(run.call_args[1]["env"]["OP_SERVICE_ACCOUNT_TOKEN"], "ops_secret")
            self.assertNotIn("ops_secret", " ".join(run.call_args[0][0]))
            with mock.patch.dict("os.environ", dict(env, OP_SERVICE_ACCOUNT_TOKEN="from_env"), clear=True):
                self.assertEqual(github_app.op_environment()["OP_SERVICE_ACCOUNT_TOKEN"], "from_env")
            path.chmod(0o640)
            with mock.patch.dict("os.environ", env, clear=True), mock.patch("subprocess.run", return_value=ok):
                with self.assertRaises(ProviderError) as loose:
                    github_app.read_key("op://v/item/key")
            self.assertNotIn("ops_secret", str(loose.exception))
        with mock.patch.dict("os.environ", {"CONTRACT_MASTER_OP_TOKEN_FILE": "/nonexistent/token"}, clear=True):
            self.assertNotIn("OP_SERVICE_ACCOUNT_TOKEN", github_app.op_environment())

    def test_push_keeps_token_out_of_argv(self):
        repo_app = app("pr")
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run:
            repo_app.push("/work", "b" * 40, "task/one")
        argv, env = run.call_args[0][0], run.call_args[1]["env"]
        self.assertFalse(any("ghs_secret" in part for part in argv))
        self.assertEqual(env["CONTRACT_MASTER_GIT_TOKEN"], "ghs_secret")
        self.assertIn("b" * 40 + ":refs/heads/task/one", argv)
        self.assertNotIn("--force", argv)

    def test_push_refuses_any_other_branch_before_git_or_github(self):
        transport = Transport()
        for branch in ("main", "", "task", "Task/one", "mytask/one", "+task/one", "refs/heads/main",
                       "refs/heads/task/one"):
            with self.subTest(branch=branch), mock.patch("subprocess.run") as run:
                with self.assertRaisesRegex(ContractError, "^Only task/ branches may be pushed$"):
                    app("pr", transport).push("/work", "b" * 40, branch)
                run.assert_not_called()
        self.assertEqual(transport.calls, [])

    def test_a_push_that_failed_is_never_taken_for_a_success(self):
        rejected = subprocess.CompletedProcess([], 1, b"", b"! [rejected] ghs_secret")
        killed = subprocess.CompletedProcess([], -9, b"", b"")
        for name, outcome in (("rejected", {"return_value": rejected}), ("killed", {"return_value": killed}),
                              ("timed out", {"side_effect": subprocess.TimeoutExpired(["git", "ghs_secret"], 120)}),
                              ("no git", {"side_effect": FileNotFoundError("ghs_secret")})):
            with self.subTest(name), mock.patch("subprocess.run", **outcome):
                with self.assertRaisesRegex(ProviderError, "^Push of task branch failed") as caught:
                    app("pr").push("/work", "b" * 40, "task/one")
                self.assertNotIn("ghs_secret", str(caught.exception))

    def test_configuration_problems(self):
        self.assertEqual(github_app.problems(POLICY), [])
        cases = {
            "not configured": {"pr": dict(POLICY["github_apps"]["pr"], app_id=None)},
            "op:// reference": {"pr": dict(POLICY["github_apps"]["pr"], key_reference="/home/key.pem")},
            "must be different": {"pr": dict(POLICY["github_apps"]["merge"])},
        }
        for message, update in cases.items():
            policy = dict(POLICY, github_apps=dict(POLICY["github_apps"], **update))
            self.assertTrue(any(message in p for p in github_app.problems(policy)), message)
        mismatch = dict(POLICY, merge_identity={"login": "someone", "type": "User"})
        self.assertTrue(any("merge_identity" in p for p in github_app.problems(mismatch)))
        self.assertEqual(github_app.base_branch({"base_ref": "origin/main"}), "main")


class PushTests(unittest.TestCase):
    """`push` with real Git. The GitHub address is redirected to a local repository; nothing leaves the machine."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work, self.remote = Path(temp.name) / "work", Path(temp.name) / "remote.git"
        settings = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "url." + str(self.remote) + ".insteadOf",
                    "GIT_CONFIG_VALUE_0": POLICY["url"] + ".git", "GIT_ALLOW_PROTOCOL": "file"}
        for name in ("AUTHOR", "COMMITTER"):
            settings.update({"GIT_" + name + "_NAME": "Test", "GIT_" + name + "_EMAIL": "test@example.com"})
        # A Git hook passes on GIT_DIR and others, which would point these commands at the real repository.
        kept = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        patched = mock.patch.dict(os.environ, {**kept, **settings}, clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        self.git("init", "-q", "--bare", str(self.remote))
        self.git("init", "-q", str(self.work))
        self.base = self.commit("base")
        self.git("-C", str(self.work), "push", "-q", str(self.remote), self.base + ":refs/heads/main")

    @staticmethod
    def git(*args):
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message, parent=None):
        if parent:
            self.git("-C", str(self.work), "reset", "-q", "--hard", parent)
        self.git("-C", str(self.work), "commit", "-q", "--allow-empty", "-m", message)
        return self.git("-C", str(self.work), "rev-parse", "HEAD")

    def branches(self):
        lines = self.git("-C", str(self.remote), "for-each-ref", "--format=%(refname) %(objectname)").splitlines()
        return dict(line.split() for line in lines)

    def test_push_moves_only_the_task_branch_and_only_forward(self):
        first = self.commit("first")
        second = self.commit("second")
        other = self.commit("other", parent=self.base)
        for commit in (first, second):  # a new branch, then a fast-forward
            app("pr").push(self.work, commit, "task/one")
            self.assertEqual(self.branches(), {"refs/heads/main": self.base, "refs/heads/task/one": commit})
        for commit in (other, first):  # another history, then a step back
            with self.subTest(commit=commit), self.assertRaises(ProviderError):
                app("pr").push(self.work, commit, "task/one")
            self.assertEqual(self.branches(), {"refs/heads/main": self.base, "refs/heads/task/one": second})


if __name__ == "__main__":
    unittest.main()
