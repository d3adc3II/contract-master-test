"""scripts/orcaup/rh3-swap.sh: OrcaUP's swap of Orca on RH3 always goes through the upgrade gate (D3S-312).

The whole script runs, on a copy whose /opt/orca and /home/d3 are temporary folders and whose system commands are
stand-ins that log their calls, so no test can touch the real host.
"""
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from contract_master.contracts import ROOT

SCRIPT = ROOT / "scripts/orcaup/rh3-swap.sh"
OLD, NEW = "1.4.314", "1.4.320"
STAGED = b"new appimage"
SHA = hashlib.sha256(STAGED).hexdigest()
STAND_INS = {
    "systemctl": 'echo "systemctl $1" >>"$CALLS"; [[ "$1" != stop || -z "${STOP_FAILS:-}" ]]',
    "runuser": '''case "$*" in
  *orca_upgrade_gate.py*) echo "gate ${*: -3}" >>"$CALLS"; echo "gate said so"
    [[ "$*" == "-u d3 -- "* && "$*" != *" ${GATE_REFUSES:-nothing} "* ]] ;;
  *"status --json"*) cat "$STATUS" ;;
  *"/orca-linux.AppImage --version") echo "some GPU noise 9.9.9" >&2; echo "$INSTALLED" ;;
esac''',
    "install": 'echo "install" >>"$CALLS"; [[ "$*" != *"${INSTALL_FAILS:-nothing}"* ]] && /bin/cp "${@: -2:1}" "${@: -1}"',
    # A failing copy leaves half a file behind, as a full disk does.
    "cp": '''if [[ "$*" == *"${COPY_FAILS:-nothing}"* ]]; then
  [[ -d "${@: -1}" ]] || echo partial >"${@: -1}"; exit 1
fi
exec /bin/cp "$@"''',
    "restorecon": ":",
    "sleep": ":",
    "seq": "echo 1 2 3",  # health checks before giving up
}


class SwapTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.opt, bin_dir = self.root / "opt", self.root / "bin"
        for path in (self.opt, bin_dir, self.root / "home/.config/orca"):
            path.mkdir(parents=True)
        (self.root / "home/.config/orca/orca.db").write_text("state")
        (self.opt / "orca-linux.AppImage").write_bytes(b"old appimage")
        (self.opt / ("orca-linux.AppImage.staged-" + NEW)).write_bytes(STAGED)
        for name, body in STAND_INS.items():
            (bin_dir / name).write_text("#!/usr/bin/env bash\n" + body + "\n")
            (bin_dir / name).chmod(0o755)
        self.script = self.root / "swap.sh"
        text = SCRIPT.read_text().replace("/opt/orca", str(self.opt)).replace("/home/d3", str(self.root / "home"))
        self.script.write_text(text)

    def swap(self, *argv, running=NEW, **env):
        """Run the script; return its exit code, the logged calls and the result line."""
        calls, status = self.root / "calls", self.root / "status.json"
        calls.write_text("")
        status.write_text(json.dumps({"ok": True, "result": {
            "runtime": {"state": "ready", "connectionState": "connected", "appVersion": running},
            "graph": {"state": "ready"}}}))
        done = subprocess.run(
            ["bash", str(self.script), *(argv or (NEW, SHA))], capture_output=True, text=True, timeout=60,
            env={"PATH": str(self.root / "bin") + ":" + os.environ["PATH"], "CALLS": str(calls),
                 "STATUS": str(status), "INSTALLED": OLD, **env})
        result = self.opt / ("rh3-swap-result-" + NEW + ".log")
        wanted = ("gate ", "systemctl stop", "systemctl start", "install")
        return (done.returncode, [call for call in calls.read_text().splitlines() if call.startswith(wanted)],
                result.read_text().strip() if result.exists() else None)

    def installed(self):
        return (self.opt / "orca-linux.AppImage").read_bytes()

    def test_healthy_swap_freezes_before_orca_stops_and_unfreezes_when_it_is_ready(self):
        code, calls, result = self.swap()
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["gate freeze --target " + NEW, "systemctl stop", "install", "systemctl start",
                                 "gate unfreeze --target " + NEW])
        self.assertTrue(result.startswith("RESULT=READY on " + NEW), result)
        self.assertEqual(self.installed(), STAGED)
        self.assertEqual([path.read_bytes() for path in self.opt.glob("*.pre-" + NEW + "-*")], [b"old appimage"])
        self.assertEqual(len(list(self.opt.glob("rh3-state-pre-" + NEW + "-*/orca.db"))), 1)

    def test_refused_gate_leaves_orca_running_and_unchanged(self):
        code, calls, result = self.swap(GATE_REFUSES="freeze")
        self.assertEqual((code, calls), (1, ["gate freeze --target " + NEW]))
        self.assertEqual(result, "RESULT=ABORTED_GATE_REFUSED (host unchanged on " + OLD + ")")
        self.assertEqual(self.installed(), b"old appimage")

    def test_wrong_checksum_never_reaches_the_gate(self):
        code, calls, result = self.swap(NEW, "0" * 64)
        self.assertEqual((code, calls), (1, []))
        self.assertTrue(result.startswith("RESULT=ABORTED_CHECKSUM_MISMATCH"), result)

    def test_unhealthy_start_rolls_back_and_stays_frozen(self):
        code, calls, result = self.swap(running=OLD)
        self.assertEqual((code, calls), (1, ["gate freeze --target " + NEW, "systemctl stop", "install",
                                             "systemctl start", "systemctl stop", "install", "systemctl start"]))
        self.assertTrue(result.startswith("RESULT=ROLLED_BACK_TO_" + OLD), result)
        self.assertEqual(self.installed(), b"old appimage")

    def test_failed_backup_installs_nothing_and_a_retry_makes_a_whole_one(self):
        for copied in ("orca.db", "orca-linux.AppImage"):
            with self.subTest(copied=copied):
                self.setUp()
                code, calls, result = self.swap(COPY_FAILS=copied)
                self.assertEqual((code, calls), (1, ["gate freeze --target " + NEW, "systemctl stop",
                                                     "systemctl start"]))
                self.assertTrue(result.startswith("RESULT=ABORTED_BACKUP_FAILED (host unchanged on " + OLD), result)
                self.assertEqual(self.installed(), b"old appimage")
                self.assertEqual(self.swap()[0], 0)
                self.assertEqual([path.read_bytes() for path in self.opt.glob("*.pre-" + NEW + "-*")],
                                 [b"old appimage"])
                self.assertEqual([path.read_text() for path in self.opt.glob("rh3-state-pre-*/*")], ["state"])

    def test_failed_install_puts_the_old_version_back(self):
        code, calls, result = self.swap(INSTALL_FAILS=".staged-" + NEW, running=OLD)
        self.assertEqual((code, calls[-1]), (1, "systemctl start"))
        self.assertTrue(result.startswith("RESULT=ABORTED_INSTALL_FAILED_ROLLED_BACK_TO_" + OLD), result)
        self.assertEqual(self.installed(), b"old appimage")

    def test_a_rollback_is_only_reported_when_the_old_version_is_healthy_again(self):
        cases = {"old version never ready": {"running": "1.0.0"}, "old version not restored": {
            "running": OLD, "INSTALL_FAILS": "orca-linux.AppImage"}}
        for name, broken in cases.items():
            with self.subTest(name):
                self.setUp()
                code, calls, result = self.swap(**broken)
                self.assertEqual(code, 1)
                self.assertTrue(result.startswith("RESULT=ROLLBACK_FAILED"), result)
                self.assertNotIn("gate unfreeze --target " + NEW, calls)

    def test_failed_stop_leaves_the_host_unchanged_and_frozen(self):
        code, calls, result = self.swap(STOP_FAILS="1")
        self.assertEqual((code, calls), (1, ["gate freeze --target " + NEW, "systemctl stop"]))
        self.assertTrue(result.startswith("RESULT=ABORTED_STOP_FAILED"), result)
        self.assertEqual(self.installed(), b"old appimage")

    def test_failed_unfreeze_is_in_the_result(self):
        result = self.swap(GATE_REFUSES="unfreeze")[2]
        self.assertTrue(result.startswith("RESULT=READY on " + NEW), result)
        self.assertIn("GATE UNFREEZE FAILED, coordinator may stay frozen", result)

    def test_unknown_installed_version_stops_before_the_gate(self):
        # Without it, a rollback could not say which version came back.
        self.assertEqual(self.swap(INSTALLED="no version"),
                         (1, [], "RESULT=ABORTED_INSTALLED_VERSION_UNREADABLE (host unchanged)"))

    def test_bad_arguments_change_nothing(self):
        before = sorted(path.name for path in self.opt.iterdir())
        for argv in ((NEW,), (NEW, "abc"), ("1.4", SHA), (NEW + "/../x", SHA), (OLD, NEW, SHA)):
            with self.subTest(argv=argv):
                self.assertEqual(self.swap(*argv), (2, [], None))
                self.assertEqual(sorted(path.name for path in self.opt.iterdir()), before)


if __name__ == "__main__":
    unittest.main()
