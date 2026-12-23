"""scripts/alma_worker_probe.py and its remote half: prove a Dispatch is isolated from RH3 (D3S-192)."""
import contextlib
import http.server
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from contract_master.contracts import ROOT


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if os.name != "posix":
    raise unittest.SkipTest("the alma-worker probe runs on Linux only (pwd, fcntl, /proc)")
import fcntl  # noqa: E402

probe, remote = load("alma_worker_probe"), load("alma_worker_probe_remote")
DISPATCH, TERMINAL = "ctx_0123456789ab", "term_ca1a43cf"


class Orca:
    def __init__(self, **changes):
        self.calls, self.versions = [], ["1.4.315", "1.4.315"]
        self.local = {"dispatchId": DISPATCH, "server": "alma-worker", "state": "running"}
        self.far = {"dispatchId": DISPATCH, "state": "running", "terminal": TERMINAL, "terminalState": "active"}
        for name, change in changes.items():
            getattr(self, name).update(change)

    def __call__(self, argv, text=False):
        self.calls.append(argv)
        if argv[1] == "status":
            version = self.versions.pop(0)
            return {"runtime": {"reachable": version is not None, "appVersion": version}}
        return self.far if "--environment" in argv else self.local


class HarnessTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.events = []

    def main(self, orca=None, checks=None, answers=(True, True), dispatch=DISPATCH):
        answers = list(answers)

        def ask(terminal):
            self.events.append("worker")
            self.assertEqual(terminal, TERMINAL)
            if isinstance(checks, Exception):
                raise checks
            return dict.fromkeys(probe.REQUIRED, "pass") if checks is None else checks

        def answer():
            self.events.append("rh3")
            return answers.pop(0)

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return probe.main([dispatch, "--state-dir", str(self.dir)], run=orca or Orca(), ask=ask, answer=answer)

    def result(self):
        return json.loads((self.dir / "probe-isolation" / (DISPATCH + ".json")).read_text())

    def test_isolated_dispatch_gives_a_passing_result(self):
        self.assertEqual(self.main(), 0)
        result = self.result()
        self.assertEqual((result["dispatch_id"], result["environment"]), (DISPATCH, "alma-worker"))
        self.assertIs(result["coordinator_credentials_blocked"], True)
        self.assertIs(result["endpoint_reachable_from_rh3"], True)
        self.assertEqual(self.events, ["rh3", "worker", "rh3"])
        self.assertEqual(result["app_version"], "1.4.315")

    def test_version_that_changed_or_vanished_during_the_probe_is_never_a_pass(self):
        for versions in (["1.4.311", "1.4.315"], ["1.4.315", None], [None, None]):
            with self.subTest(versions=versions):
                orca = Orca()
                orca.versions = list(versions)
                self.assertEqual(self.main(orca), 1)
                self.assertIs(self.result()["coordinator_credentials_blocked"], False)
                self.assertIsNone(self.result()["app_version"])

    def test_gate_records_the_harness_result(self):
        self.main()
        result = self.result()
        for field in ("dispatch_id", "environment", "checked_at", "app_version", "endpoint_reachable_from_rh3",
                      "coordinator_credentials_blocked"):
            self.assertIn('result["' + field + '"]', (ROOT / "scripts/orca_upgrade_gate.py").read_text())
            self.assertIsNotNone(result[field])

    def test_endpoint_down_on_either_side_is_never_a_pass(self):
        for answers in ((False, True), (True, False)):
            with self.subTest(answers=answers):
                self.assertEqual(self.main(answers=answers), 1)
                self.assertIs(self.result()["endpoint_reachable_from_rh3"], False)
                self.assertIs(self.result()["coordinator_credentials_blocked"], False)

    def test_every_required_check_must_pass(self):
        for name in probe.REQUIRED:
            for value in ("fail", "inconclusive", True, None):
                with self.subTest(name=name, value=value):
                    checks = {**dict.fromkeys(probe.REQUIRED, "pass"), name: value}
                    if value is None:
                        del checks[name]
                    self.assertEqual(self.main(checks=checks), 1)
                    self.assertIs(self.result()["coordinator_credentials_blocked"], False)

    def test_failed_remote_run_replaces_an_earlier_pass(self):
        self.main()
        self.assertEqual(self.main(checks=subprocess.CalledProcessError(255, "ssh")), 1)
        self.assertIs(self.result()["coordinator_credentials_blocked"], False)

    def test_wrong_dispatch_host_or_released_worker_is_not_probed(self):
        for orca in (Orca(local={"server": "other"}), Orca(local={"dispatchId": "ctx_1"}),
                     Orca(far={"dispatchId": "ctx_1"}), Orca(far={"terminalState": "released"}),
                     Orca(far={"terminal": None}), Orca(far={"terminal": "x; reboot"})):
            with self.subTest(local=orca.local, far=orca.far):
                self.assertEqual(self.main(orca), 1)
                self.assertEqual(self.events, [])
                self.assertFalse((self.dir / "probe-isolation" / (DISPATCH + ".json")).exists())

    def test_dispatch_id_cannot_leave_the_result_directory(self):
        orca = Orca()
        self.assertEqual(self.main(orca, dispatch="../x"), 1)
        self.assertEqual(orca.calls, [])

    def test_second_probe_of_the_same_dispatch_is_refused_while_one_runs(self):
        lock = self.dir / "probe-isolation" / (DISPATCH + ".lock")
        lock.parent.mkdir(parents=True)
        with open(lock, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.main(), 1)
        self.assertEqual(self.events, [])
        self.assertFalse((self.dir / "probe-isolation" / (DISPATCH + ".json")).exists())
        self.assertEqual(self.main(), 0, "the lock is released with the first run")

    def test_harness_only_reads_from_orca(self):
        orca = Orca()
        self.main(orca)
        self.assertEqual({tuple(argv[1:3]) for argv in orca.calls},
                         {("orchestration", "worker-show"), ("status", "--environment")})

    def test_remote_command_survives_the_ssh_shell(self):
        argv = probe.ssh_argv(TERMINAL)
        self.assertEqual(argv[0], "ssh")
        script = "import sys; print(sys.argv[1:], len(SOURCE))"
        done = subprocess.run(["sh", "-c", argv[-1].replace("sudo -n ", "", 1)], input=script, text=True,
                              capture_output=True, check=True)
        self.assertIn(TERMINAL, done.stdout)
        self.assertTrue(done.stdout.strip().endswith(str(len(script))))


class Answer(http.server.BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        self.send_response(self.status)
        self.send_header("Location", "http://127.0.0.1:9/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class EndpointTests(unittest.TestCase):
    def serve(self, status):
        handler = type("Handler", (Answer,), {"status": status})
        server = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def answers(self, port, proxy=None):
        env = {"no_proxy": "", "NO_PROXY": ""}
        if proxy:
            env.update(http_proxy="http://127.0.0.1:" + str(proxy), HTTP_PROXY="http://127.0.0.1:" + str(proxy))
        with mock.patch.dict(os.environ, env), mock.patch.object(probe, "HOST", "127.0.0.1"), \
                mock.patch.object(probe, "PORT", port):
            return probe.endpoint_answers()

    @staticmethod
    def closed_port():
        with socket.socket() as spare:
            spare.bind(("127.0.0.1", 0))
            return spare.getsockname()[1]

    def test_only_a_direct_200_from_the_endpoint_counts(self):
        self.assertIs(self.answers(self.serve(200)), True)
        for status in (302, 500):
            with self.subTest(status=status):
                self.assertIs(self.answers(self.serve(status)), False)
        self.assertIs(self.answers(self.closed_port()), False)

    def test_a_proxy_never_answers_for_the_endpoint(self):
        self.assertIs(self.answers(self.closed_port(), proxy=self.serve(200)), False)


class RemoteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def process(self, pid, env, uid=991, start=100, cgroup="0::/system.slice/orca-worker.service",
                caps="0000000000000000", nnp=1):
        folder = self.root / str(pid)
        folder.mkdir()
        (folder / "environ").write_bytes(b"\0".join(item.encode() for item in env) + b"\0")
        (folder / "status").write_text("Uid:\t{0}\t{0}\t{0}\t{0}\nCapEff:\t{1}\nNoNewPrivs:\t{2}\n".format(
            uid, caps, nnp))
        (folder / "stat").write_text("{} (a b) c) S ".format(pid) + " ".join(["0"] * 18) + " {} 0\n".format(start))
        (folder / "cgroup").write_text(cgroup + "\n")

    def find(self):
        return remote.processes(self.root, 991, TERMINAL)

    def test_only_the_worker_users_processes_of_that_terminal_are_found_oldest_first(self):
        mine = ["ORCA_TERMINAL_HANDLE=" + TERMINAL]
        self.process(30, mine, start=300)
        self.process(40, mine, start=200)
        self.process(10, mine, uid=0)
        self.process(20, ["ORCA_TERMINAL_HANDLE=" + TERMINAL + "9"])
        (self.root / "self").mkdir()
        self.assertEqual([item["pid"] for item in self.find()], [40, 30])

    def test_process_checks(self):
        mine = ["ORCA_TERMINAL_HANDLE=" + TERMINAL, "PATH=/usr/bin", "ORCA_AGENT_HOOK_TOKEN=x"]
        self.process(10, mine)
        self.assertEqual(remote.process_checks(self.find()),
                         {"service": "pass", "privileges": "pass", "environment": "pass"})
        self.process(11, mine + ["GH_TOKEN=secret"], cgroup="0::/user.slice", nnp=0)
        self.assertEqual(remote.process_checks(self.find()),
                         {"service": "fail", "privileges": "fail", "environment": "fail"})

    def test_credential_variable_names(self):
        for name in ("GITHUB_TOKEN", "LINEAR_API_KEY", "OP_SERVICE_ACCOUNT_TOKEN", "ANTHROPIC_API_KEY",
                     "SSH_AUTH_SOCK", "OPENAI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
            self.assertTrue(remote.CREDENTIAL_NAME.match(name), name)
        for name in ("PATH", "HOME", "ORCA_MCP_TOKEN", "GIT_CONFIG_GLOBAL", "OPENCODE_CONFIG"):
            self.assertFalse(remote.CREDENTIAL_NAME.match(name), name)

    def environment(self, *env):
        self.process(10, ["ORCA_TERMINAL_HANDLE=" + TERMINAL, *env])
        try:
            return remote.process_checks(self.find())["environment"]
        finally:
            shutil.rmtree(self.root / "10")

    def test_orcas_own_plugin_folder_is_not_a_credential(self):
        """Orca sets this variable for a worker it starts in a terminal (D3S-317)."""
        folder = "/var/lib/orca-worker/data/Orca/claude-agent-view/59db5257e3603608ed08/orca-agent-view"
        self.assertEqual(self.environment("CLAUDE_CODE_PLUGIN_DIRS=" + folder), "pass")
        for value in ("", "secret", folder + ":secret", folder + "\n", folder + "/../../secret", "x" + folder,
                      folder.replace("59db5257e3603608ed08", "secret"), folder.replace("orca-worker", "other")):
            with self.subTest(value=value):
                self.assertEqual(self.environment("CLAUDE_CODE_PLUGIN_DIRS=" + value), "fail")
        for name in ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_PLUGIN_DIRS_TOKEN", "GH_TOKEN"):
            with self.subTest(name=name):
                self.assertEqual(self.environment(name + "=" + folder), "fail")
        self.assertEqual(self.environment("CLAUDE_CODE_PLUGIN_DIRS=" + folder, "CLAUDE_CODE_PLUGIN_DIRS=secret"),
                         "fail", "a repeated name is checked each time")

    def test_a_process_record_holds_no_variable_value(self):
        self.process(10, ["ORCA_TERMINAL_HANDLE=" + TERMINAL, "GH_TOKEN=secret", "CLAUDE_CODE_PLUGIN_DIRS=secret"])
        self.assertNotIn("secret", repr(self.find()))

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_path_outcomes(self):
        readable, locked = self.root / "readable", self.root / "locked"
        readable.write_text("x")
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.assertEqual(remote.path_check(str(readable)), "fail")
        self.assertEqual(remote.path_check(str(self.root)), "fail")
        self.assertEqual(remote.path_check(str(locked)), "pass")
        # A search-only directory hides its listing, not a child opened by its full name.
        searchable = self.root / "searchable"
        searchable.mkdir()
        (searchable / "token").write_text("x")
        searchable.chmod(0o111)
        self.addCleanup(searchable.chmod, 0o700)
        self.assertEqual(remote.path_check(str(searchable)), "inconclusive")
        self.assertEqual(remote.path_check(str(self.root / "missing")), "pass")
        with mock.patch.object(remote.os, "open", side_effect=OSError(5, "I/O error")):
            self.assertEqual(remote.path_check(str(readable)), "inconclusive")

    def test_endpoint_outcomes(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            self.assertEqual(remote.endpoint_check("127.0.0.1", port), "fail")
        self.assertEqual(remote.endpoint_check("127.0.0.1", port), "fail", "a refusal proves the host was reached")
        for error, outcome in ((socket.timeout(), "pass"), (PermissionError(1, "x"), "pass"),
                               (OSError(101, "unreachable"), "pass"), (OSError(5, "I/O"), "inconclusive")):
            with self.subTest(error=error), mock.patch.object(remote.socket, "create_connection", side_effect=error):
                self.assertEqual(remote.endpoint_check("10.0.0.1", 1), outcome)

    def test_inner_command_enters_the_process_without_privileges(self):
        argv = remote.inner_argv(77, 991, 990, "SOURCE", ["h", "1"])
        joined = " ".join(argv)
        self.assertTrue(joined.startswith("/usr/bin/nsenter --target 77 --mount --net -- /usr/bin/setpriv "))
        for flag in ("--reuid 991", "--regid 990", "--clear-groups", "--no-new-privs", "--bounding-set -all"):
            self.assertIn(flag, joined)

    def test_inner_mode_reports_every_path_and_the_endpoint(self):
        with mock.patch.object(remote, "path_check", return_value="pass"), \
                mock.patch.object(remote, "endpoint_check", return_value="pass"):
            names = set(remote.inner("10.0.0.1", 1))
        self.assertEqual(names | {"service", "privileges", "environment", "same_process"}, set(probe.REQUIRED))

    def test_no_process_for_the_terminal_is_an_error(self):
        with self.assertRaises(SystemExit):
            remote.outer(TERMINAL, "10.0.0.1", 1, source="", root=self.root, uid=991, gid=991)


if __name__ == "__main__":
    unittest.main()
