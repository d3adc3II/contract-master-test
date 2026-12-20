"""scripts/coordinator_cost.py: per-turn cost baseline (docs/plans/coordinator-token-reduction.md)."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from contract_master.contracts import ROOT

SPEC = importlib.util.spec_from_file_location("coordinator_cost", ROOT / "scripts/coordinator_cost.py")
cost = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cost)


def assistant(request, usage, command=None, model="claude-opus-5-5"):
    content = [{"type": "tool_use", "id": "t-" + request, "name": "Bash", "input": {"command": command}}] \
        if command else [{"type": "text", "text": "x"}]
    return {"type": "assistant", "requestId": request, "timestamp": "2026-12-08T20:09:00Z",
            "message": {"model": model, "usage": usage, "content": content}}


def granted(request, lease="0adf94c6bbd5c1b7651a0c3a"):
    """The tool result of a turn-start call that got the lease."""
    output = json.dumps({"ok": True, "result": {"lease": lease, "expires": "2026-12-08T21:33:43+00:00"}}, indent=2)
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t-" + request, "content": output}]}}


def usage(read, write, out, ttl="1h"):
    return {"input_tokens": 1, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
            "cache_creation": {"ephemeral_" + ttl + "_input_tokens": write}, "output_tokens": out}


class CoordinatorCostTests(unittest.TestCase):
    def write(self, directory, name, events):
        path = Path(directory) / (name + ".jsonl")
        path.write_text("\n".join(json.dumps(event) for event in events) + "\nnot json\n")
        return path

    def test_session_is_split_at_turn_end_and_deduplicated_by_request(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write(directory, "abcdef12-session", [
                assistant("r1", usage(0, 1000000, 0), "python3 -m contract_master turn-start"),
                assistant("r1", usage(0, 1000000, 0), "python3 -m contract_master turn-start"),
                assistant("r2", usage(1000000, 0, 100000), "python3 -m contract_master turn-end L"),
                assistant("r3", usage(5000000, 0, 0)),
            ])
            row = cost.session(path)
        self.assertEqual(row["session"], "abcdef12")
        self.assertEqual(row["requests"], 3)
        self.assertEqual(row["turn_end_request"], 2)
        self.assertEqual(row["first_context"], 1000001)
        self.assertEqual(row["peak_context"], 5000001)
        # turn: 1M 1h writes ($8) + 1M reads ($0.20) + 100K output ($2) + 2 input tokens
        self.assertAlmostEqual(row["usd_turn"], 10.200008, places=5)
        self.assertAlmostEqual(row["usd_after"], 1.000004, places=5)
        self.assertAlmostEqual(row["after_share"], 1.000004 / 11.200012, places=5)

    def test_five_minute_writes_and_sessions_without_a_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write(directory, "s5m", [assistant("r1", usage(0, 1000000, 0, ttl="5m"))])
            row = cost.session(path)
            self.assertIsNone(row["turn_end_request"])
            self.assertAlmostEqual(row["usd_turn"], 5.000004, places=5)
            self.assertEqual(row["usd_after"], 0)
            self.write(directory, "turn", [assistant("r1", usage(0, 10, 0), "python3 -m contract_master turn-start"),
                                           granted("r1")])
            names = [row["session"] for row in cost.sessions(Path(directory), limit=10)]
        self.assertEqual(names, ["turn"])

    def test_resumed_session_counts_each_request_once(self):
        """A resumed session copies the original's requests into its own transcript."""
        with tempfile.TemporaryDirectory() as directory:
            first = [assistant("r1", usage(0, 1000000, 0), "python3 -m contract_master turn-start"), granted("r1"),
                     assistant("r2", usage(0, 0, 0), "python3 -m contract_master turn-end L")]
            for event in first:
                event["timestamp"] = "2026-12-08T15:55:00Z"
            copied = [dict(event, requestSessionId="original") for event in first]
            resumed = copied + [dict(assistant("r3", usage(0, 1000000, 0)), timestamp="2026-12-08T17:00:00Z")]
            self.write(directory, "original", first)
            self.write(directory, "resumed", resumed)
            rows = {row["session"]: row for row in cost.sessions(Path(directory), limit=10)}
        self.assertEqual(rows["original"]["requests"], 2)
        self.assertAlmostEqual(rows["original"]["usd_turn"], 8.000008, places=5)
        self.assertEqual(rows["resumed"]["requests"], 1)
        self.assertEqual(rows["resumed"]["turn_end_request"], 0)
        self.assertAlmostEqual(rows["resumed"]["usd_turn"], 0)
        self.assertAlmostEqual(rows["resumed"]["usd_after"], 8.000004, places=5)
        self.assertIn("| 1 (0) |", cost.table([rows["resumed"]]))

    def test_only_sessions_whose_turn_start_got_the_lease_count(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write(directory, "chained", [assistant(
                "r1", usage(0, 10, 0), "git fetch -q origin && python3 -m contract_master turn-start 2>&1"), granted("r1")])
            self.write(directory, "newline", [
                assistant("r2", usage(0, 10, 0), "date\npython3 -m contract_master turn-start"), granted("r2")])
            refused = granted("r6")
            refused["message"]["content"][0]["content"] = "Exit code 1\n{\"ok\": false, \"error\": \"lease held\"}"
            self.write(directory, "refused", [
                assistant("r6", usage(0, 10, 0), "python3 -m contract_master turn-start"), refused])
            # A chat session whose script quotes the command: it matches, but no lease comes back.
            quoted = granted("r3")
            quoted["message"]["content"][0]["content"] = "AssertionError: Lists differ\nFAILED (failures=1)"
            self.write(directory, "quoted", [assistant("r3", usage(0, 10, 0),
                                                       "python3 - <<'EOF'\nx = '&& python3 -m contract_master turn-start'\nEOF"),
                                             quoted])
            self.write(directory, "grep", [assistant("r4", usage(0, 10, 0), "grep -n turn-start docs/operations/orca.md")])
            text = assistant("r5", usage(0, 10, 0))
            text["message"]["content"] = [{"type": "text", "text": "python3 -m contract_master turn-start"}]
            self.write(directory, "text", [text])
            names = sorted(row["session"] for row in cost.sessions(Path(directory), limit=10))
        self.assertEqual(names, ["chained", "newline"])

    def test_turns_that_start_with_preflight_count(self):
        """docs/plans/preflight-idle-skip.md: a turn opens with `preflight --hold`, often never `turn-start`."""
        def result(request, output):
            return {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t-" + request, "content": output}]}}

        with tempfile.TemporaryDirectory() as directory:
            self.write(directory, "idle", [
                assistant("p1", usage(0, 10, 0), "python3 -m contract_master doctor && "
                          "python3 -m contract_master preflight --hold > /tmp/p.json; echo $?"),
                result("p1", '{"ok": true, "result": {"idle": true, "reason": null, "lease": null}}\n3')])
            self.write(directory, "background", [
                assistant("p2", usage(0, 10, 0), "python3 -m contract_master preflight --hold > /tmp/p.json"),
                result("p2", "Command running in background with ID: b1. Output is being written to: /tmp/o")])
            self.write(directory, "quoted", [
                assistant("p3", usage(0, 10, 0), "python3 - <<'EOF'\nx = '&& python3 -m contract_master preflight'\nEOF"),
                result("p3", "AssertionError: Lists differ\nFAILED (failures=1)")])
            self.write(directory, "claimed", [
                assistant("p4", usage(0, 10, 0), "python3 -m contract_master turn-claim"),
                result("p4", '{"ok": true, "result": {"claimed": true, "lease": "0adf94c6bbd5c1b7651a0c3a"}}')])
            self.write(directory, "unclaimed", [
                assistant("p5", usage(0, 10, 0), "python3 -m contract_master turn-claim"),
                result("p5", '{"ok": true, "result": {"claimed": false, "lease": null}}')])
            names = sorted(row["session"] for row in cost.sessions(Path(directory), limit=10))
        self.assertEqual(names, ["backgrou", "claimed", "idle"])

    def test_default_directory_follows_the_checkout_path(self):
        self.assertEqual(cost.default_directory(Path("/home/d3/orca/workspaces/Main/contract-master")).name,
                         "-home-d3-orca-workspaces-Main-contract-master")

    def test_subagents_are_priced_by_their_model_and_kept_out_of_the_peak(self):
        """Claude Code writes a subagent's requests to <session>/subagents/agent-*.jsonl (D3S-197)."""
        with tempfile.TemporaryDirectory() as directory:
            main = self.write(directory, "abcdef12-main", [
                assistant("r1", usage(0, 100000, 0), "python3 -m contract_master turn-start"), granted("r1")])
            nested = Path(directory) / "abcdef12-main" / "subagents"
            nested.mkdir(parents=True)
            self.write(nested, "agent-a1", [
                dict(assistant("s1", usage(0, 50000, 1000, ttl="5m"), model="claude-haiku-5-5"), isSidechain=True),
                dict(assistant("s2", usage(150000, 0, 1000), model="claude-haiku-5-5"), isSidechain=True)])
            self.write(nested, "agent-a2", [assistant("s3", usage(0, 0, 1000000), model="claude-sonnet-5-5")])
            row = cost.session(main)
            rows = cost.sessions(Path(directory), limit=10)
        self.assertEqual([r["session"] for r in rows], ["abcdef12"])
        self.assertEqual(row["requests"], 1)
        self.assertEqual(row["peak_context"], 100001)
        self.assertEqual(row["subagent_requests"], 3)
        self.assertEqual(row["subagent_tokens"], 50001 + 1000 + 150001 + 1000 + 1 + 1000000)
        # s1: haiku under 100K: 50K 5m writes at $0.125/M + 1K output at $0.50/M (+1 input token)
        # s2: haiku over 100K: 150K reads at $0.05/M + 1K output at $2.50/M (+1 input token at $0.50/M)
        # s3: sonnet: 1M output at $10/M (+1 input token at $2/M)
        expected = (50000 * 0.125 + 1000 * 0.5 + 0.1 + 150000 * 0.05 + 1000 * 2.5 + 0.5 + 10e6 + 2) / 1e6
        self.assertAlmostEqual(row["usd_subagents"], expected, places=7)
        self.assertAlmostEqual(row["usd_turn"], 0.800004, places=6)

    def test_unknown_models_are_priced_as_opus(self):
        self.assertEqual(cost.usd(usage(0, 0, 1000000), "claude-something-new"), 20.000004)

    def test_table_has_one_row_per_session(self):
        rows = [{"session": "abc", "start": "2026-12-08T20:09", "requests": 3, "turn_end_request": 2,
                 "first_context": 47644, "peak_context": 155784, "usd_turn": 1.71, "usd_after": 0.77,
                 "after_share": 0.31, "subagent_requests": 4, "subagent_tokens": 61234, "usd_subagents": 0.012}]
        table = cost.table(rows)
        self.assertEqual(len(table.splitlines()), 3)
        self.assertIn("| `abc` | 2026-12-08T20:09 | 3 (2) | 47.6K | 155.8K | 1.71 | 0.77 | 31% | 4 | 61.2K | 0.01 |",
                      table)


if __name__ == "__main__":
    unittest.main()
