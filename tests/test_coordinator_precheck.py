"""The coordinator precheck holds the turn lease and hands its result to the turn (D3S-266).

docs/plans/preflight-precheck-hold.md. The precheck is the shell string in
config/orca-automation.json; the turn reads the result file that the precheck writes.
"""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULT = "$HOME/.local/state/contract-master/preflight-hold.json"


def precheck():
    return json.loads((ROOT / "config/orca-automation.json").read_text())["precheck"]


class PrecheckHoldsLease(unittest.TestCase):
    def test_precheck_runs_preflight_with_hold(self):
        self.assertIn("python3 -m contract_master preflight --hold", precheck())

    def test_bare_preflight_no_longer_discards_its_result(self):
        self.assertNotIn("preflight >/dev/null", precheck())

    def test_result_is_written_through_a_part_file_and_renamed(self):
        text = precheck()
        self.assertIn(f'> "{RESULT}.part"', text)
        self.assertIn(f'mv -f "{RESULT}.part" "{RESULT}"', text)

    def test_stale_result_is_removed_before_preflight_runs(self):
        text = precheck()
        self.assertIn(f'rm -f "{RESULT}"', text)
        self.assertLess(text.index(f'rm -f "{RESULT}"'), text.index("preflight --hold"))

    def test_idle_exit_three_still_skips_the_tick(self):
        self.assertIn("-ne 3", precheck())

    def test_turn_check_still_refuses_a_live_lease(self):
        self.assertIn("python3 -m contract_master turn-check", precheck())

    def test_timeout_stays_at_the_orca_cap(self):
        config = json.loads((ROOT / "config/orca-automation.json").read_text())
        self.assertEqual(config["precheck_timeout_seconds"], 600)


class PromptReusesTheHeldLease(unittest.TestCase):
    def setUp(self):
        self.prompt = (ROOT / "docs/operations/coordinator-prompt.md").read_text()

    def test_prompt_claims_the_lease_and_never_reads_the_held_file(self):
        self.assertIn("`turn-claim`", self.prompt)
        self.assertNotIn("preflight-hold.json", self.prompt)

    def test_prompt_does_not_background_preflight_any_more(self):
        head = "\n".join(self.prompt.splitlines()[:12])
        self.assertNotIn("in the background", head)

    def test_prompt_only_runs_preflight_when_no_lease_is_held(self):
        head = " ".join(self.prompt.split()[:120])
        self.assertIn("Otherwise run `preflight --hold`", head)
        self.assertIn('`"claimed": true`', head)


if __name__ == "__main__":
    unittest.main()
