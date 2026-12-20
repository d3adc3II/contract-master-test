"""D3S-185: warn when a prompt goes to a coordinator session after its turn has ended."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from contract_master import followup_hook, transcripts
from contract_master.contracts import ROOT

LEASE = "0adf94c6bbd5c1b7651a0c3a"


def call(tool_id, command):
    return {"type": "assistant", "requestId": "r-" + tool_id, "message": {"content": [
        {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}]}}


def result(tool_id, payload):
    output = payload if isinstance(payload, str) else json.dumps({"ok": True, "result": payload}, indent=2)
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": output}]}}


def started(tool_id="s1"):
    return [call(tool_id, "python3 -m contract_master turn-start"), result(tool_id, {"lease": LEASE, "expires": "x"})]


def ended(tool_id="e1", released=True):
    return [call(tool_id, "python3 -m contract_master turn-end " + LEASE), result(tool_id, {"released": released})]


def prompt(text="PR merged"):
    return {"type": "user", "message": {"role": "user", "content": text}}


class FollowupHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def transcript(self, events, name="session"):
        path = Path(self.temp.name) / (name + ".jsonl")
        path.write_text("\n".join(json.dumps(event) for event in events) + "\nnot json\n")
        return path

    def hook(self, raw):
        out = io.StringIO()
        code = followup_hook.main(stdin=io.StringIO(raw), stdout=out)
        return code, out.getvalue()

    def run_on(self, events):
        path = self.transcript(events)
        return self.hook(json.dumps({"hook_event_name": "UserPromptSubmit", "transcript_path": str(path),
                                     "prompt": "x"}))

    def assertWarns(self, events):
        code, out = self.run_on(events)
        self.assertEqual(code, 0)
        output = json.loads(out)
        self.assertIn("/clear", output["systemMessage"])
        self.assertIn("new session", output["systemMessage"])
        self.assertIn("/compact", output["systemMessage"])
        self.assertIn("/effort low", output["systemMessage"])
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("turn-end", output["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(len(output["hookSpecificOutput"]["additionalContext"].splitlines()), 1)
        self.assertNotIn("decision", output)
        self.assertNotIn("continue", output)

    def assertSilent(self, events):
        self.assertEqual(self.run_on(events), (0, ""))

    def test_warns_after_a_successful_turn_end_and_on_every_later_prompt(self):
        session = started() + ended()
        self.assertWarns(session + [prompt()])
        self.assertWarns(session + [prompt(), prompt("and another"), call("g", "git status"), result("g", "clean")])

    def test_silent_without_a_successful_turn_end(self):
        self.assertSilent(started() + [prompt()])
        self.assertSilent(started() + ended(released=False))
        refused = [call("e1", "python3 -m contract_master turn-end " + LEASE),
                   result("e1", "Exit code 1\n{\"ok\": false, \"error\": \"Turn lease lost\"}")]
        self.assertSilent(started() + refused)

    def test_silent_when_turn_end_is_only_mentioned(self):
        grep = [call("g1", "grep -n 'turn-end' docs/operations/coordinator-prompt.md"),
                result("g1", '"released": true')]
        quoted = [call("q1", "python3 - <<'EOF'\nx = 'python3 -m contract_master turn-end L'\nEOF"),
                  result("q1", {"released": True})]
        text = {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Now run python3 -m contract_master turn-end L"}]}}
        for events in (grep, quoted, [text]):
            with self.subTest(events=events[0]):
                self.assertSilent(started() + events + [prompt()])

    def test_chat_session_without_turn_start_is_silent(self):
        self.assertSilent([prompt("work on D3S-185"), call("g", "grep -rn turn-end ."), result("g", "...")])
        # A chat session cannot end a turn it never started.
        self.assertSilent(ended())

    def test_new_turn_after_turn_end_is_silent_until_it_ends(self):
        self.assertSilent(started() + ended() + started("s2"))
        self.assertWarns(started() + ended() + started("s2") + ended("e2"))

    def test_turn_on_the_prechecks_lease_counts(self):
        """D3S-283: a scheduled turn runs `turn-claim`, never `turn-start` or `preflight`."""
        claim = call("c1", "python3 -m contract_master turn-claim")
        claimed = [claim, result("c1", {"claimed": True, "lease": LEASE, "reason": "queued", "file": "/f"})]
        refused = [claim, result("c1", {"claimed": False, "lease": None, "reason": "no live lease", "file": None})]
        self.assertSilent(claimed + [prompt()])
        self.assertWarns(claimed + ended() + [prompt()])
        self.assertSilent(refused + ended() + [prompt()])

    def test_chained_turn_end_counts(self):
        events = started() + [call("e1", "python3 -m contract_master flush --lease L && "
                                         "python3 -m contract_master turn-end L"),
                              result("e1", {"released": True})]
        self.assertWarns(events)

    def test_errors_exit_zero_silently(self):
        missing = Path(self.temp.name) / "missing.jsonl"
        for raw in ("", "not json", "[]", json.dumps({"transcript_path": 5}),
                    json.dumps({"transcript_path": str(missing)}), json.dumps({"transcript_path": self.temp.name})):
            with self.subTest(raw=raw):
                self.assertEqual(self.hook(raw), (0, ""))

    def test_five_megabyte_transcript_is_fast(self):
        filler = prompt("x" * 1000)
        events = started() + [filler] * 5000 + ended()
        path = self.transcript(events)
        self.assertGreater(path.stat().st_size, 5_000_000)
        begin = time.perf_counter()
        self.assertTrue(transcripts.turn_ended(path))
        self.assertLess(time.perf_counter() - begin, 0.2)

    def test_settings_register_the_hook_without_a_matcher(self):
        settings = json.loads((ROOT / ".claude/settings.json").read_text())
        commands = [hook["command"] for group in settings["hooks"]["UserPromptSubmit"] for hook in group["hooks"]]
        self.assertEqual(commands, ['cd "$CLAUDE_PROJECT_DIR" && python3 -m contract_master.followup_hook'])


if __name__ == "__main__":
    unittest.main()
