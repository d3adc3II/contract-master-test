"""`turn-claim` hands the precheck's lease to exactly one turn (D3S-283, docs/plans/precheck-lease-claim.md)."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contract_master import preflight
from contract_master.contracts import ROOT
from contract_master.store import Store
from contract_master.turns import TurnLease


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


class ClaimTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.held = Path(temp.name) / "preflight-hold.json"
        self.taken = Path(temp.name) / "preflight-claimed.json"
        self.clock = Clock()
        self.turns = TurnLease(Store(Path(temp.name) / "state.sqlite3"), self.clock)

    def write(self, lease):
        self.held.write_text(json.dumps({"ok": True, "result": {
            "idle": False, "reason": "queued", "lease": lease, "brief": {"tasks": ["t"]}}}))

    def claim(self):
        return preflight.claim(self.turns, self.held)

    def assertRefused(self):
        result = self.claim()
        self.assertIs(result["claimed"], False)
        self.assertIsNone(result["lease"])
        self.assertFalse(self.held.exists())
        self.assertFalse(self.taken.exists())

    def test_live_lease_is_claimed_and_the_results_stay_readable(self):
        lease = self.turns.start()["lease"]
        self.write(lease)
        self.assertEqual(self.claim(), {"claimed": True, "lease": lease, "reason": "queued", "file": str(self.taken)})
        self.assertEqual(json.loads(self.taken.read_text())["result"]["brief"], {"tasks": ["t"]})

    def test_second_claim_gets_nothing_and_leaves_the_first_alone(self):
        lease = self.turns.start()["lease"]
        self.write(lease)
        self.claim()
        self.assertIs(self.claim()["claimed"], False)
        self.assertTrue(self.taken.exists())
        self.assertEqual(self.turns.end(lease), {"released": True})

    def test_finished_lease_is_refused(self):
        lease = self.turns.start()["lease"]
        self.write(lease)
        self.turns.end(lease)
        self.assertRefused()

    def test_expired_lease_is_refused(self):
        self.write(self.turns.start()["lease"])
        self.clock.now += 61 * 60
        self.assertRefused()

    def test_replaced_lease_is_refused_and_the_new_turn_keeps_its_own(self):
        old = self.turns.start()["lease"]
        self.write(old)
        self.turns.end(old)
        new = self.turns.start()["lease"]
        self.assertRefused()
        self.assertEqual(self.turns.end(new), {"released": True})

    def test_claim_extends_the_lease(self):
        lease = self.turns.start()["lease"]
        self.write(lease)
        self.clock.now += 59 * 60
        self.claim()
        self.clock.now += 59 * 60
        with self.turns.store.transaction() as db:
            self.turns.require(db, lease)

    def test_result_without_a_lease_or_not_json_is_refused(self):
        for text in ("", "not json", "[]", "{}", '{"result": null}', '{"result": {"lease": null}}',
                     '{"result": {"lease": 5}}'):
            with self.subTest(text=text):
                self.held.write_text(text)
                self.assertRefused()

    def test_missing_file_is_refused(self):
        self.assertRefused()

    def test_unexpected_error_puts_the_result_back_for_a_retry(self):
        lease = self.turns.start()["lease"]
        self.write(lease)
        with mock.patch.object(self.turns, "require", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                self.claim()
        self.assertFalse(self.taken.exists())
        self.assertEqual(self.claim()["lease"], lease)

    def test_command_reads_the_file_the_precheck_writes(self):
        precheck = json.loads((ROOT / "config/orca-automation.json").read_text())["precheck"]
        with tempfile.TemporaryDirectory() as home:
            held = Path(home) / ".local/state/contract-master/preflight-hold.json"
            self.assertIn('"$HOME/' + str(held.relative_to(home)) + '"', precheck)
            held.parent.mkdir(parents=True)
            database = Path(home) / "state.sqlite3"
            lease = TurnLease(Store(database)).start()["lease"]
            held.write_text(json.dumps({"ok": True, "result": {"reason": "queued", "lease": lease}}))
            done = subprocess.run([sys.executable, "-m", "contract_master", "--database", str(database), "turn-claim"],
                                  cwd=ROOT, env={**os.environ, "HOME": home}, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)["result"]["lease"], lease)


if __name__ == "__main__":
    unittest.main()
