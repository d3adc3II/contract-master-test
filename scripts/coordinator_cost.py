#!/usr/bin/env python3
"""Per-turn token cost of coordinator sessions, from Claude Code session transcripts (read-only).

Used for the baseline and the Phase 4 comparison in docs/plans/coordinator-token-reduction.md.
A session counts when one of its Bash calls ran `python3 -m contract_master turn-start` as a command
and got the lease back (`"lease": "<hex>"` in that call's result), claimed the precheck's lease with
`turn-claim`, or ran `preflight` (contract_master/transcripts.py); a refused turn-start, a grep or a
chat session that only quotes the command does not count. Usage is deduplicated by request ID
across sessions: a resumed session copies the earlier transcript, so each request goes to the session that started
first (then ended first). Each session is split at its first `turn-end` command (a grep or quote does not count): "after" is what follow-ups
in the same session cost; 0 means the turn ended in the session it resumed.
Subagent requests (Claude Code writes them to <session>/subagents/agent-*.jsonl) are reported in their
own columns and kept out of the session's context columns, so a saving from searching in a subagent is
shown net of what the subagent cost.
Dollars are list price (pricing page, 2026-12-11). Session requests are priced as Opus 5.5, the coordinator
model; subagent requests by their own model, and an unknown model as Opus 5.5:
Opus 5.5 $4/M input, $20/M output, $0.20/M cache read, $5/M 5-minute and $8/M 1-hour cache writes;
Sonnet 5.5 $2, $10, $0.10, $2.50, $4; Haiku 5.5 $0.10, $0.50, $0.01, $0.125, $0.20 up to a 100K-token
prompt and five times that above it. A subscription weighs quota differently.

    python3 scripts/coordinator_cost.py [--dir DIR] [--limit N] [--json]
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contract_master.transcripts import TURN_END, events, ran_turn_start  # noqa: E402

PRICE = {"input": 4.0, "output": 20.0, "read": 0.20, "write_5m": 5.0, "write_1h": 8.0}
PRICES = {"claude-opus-5-5": PRICE,
          "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "read": 0.10, "write_5m": 2.5, "write_1h": 4.0},
          "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "read": 0.01, "write_5m": 0.125, "write_1h": 0.20}}
HAIKU_LONG_PROMPT = 100000  # Haiku 5.5 prompts above this pay five times the price


def default_directory(checkout=ROOT):
    """Claude Code keeps a checkout's transcripts under its path with '/' and '.' as '-'."""
    name = str(checkout).replace("/", "-").replace(".", "-")
    return Path.home() / ".claude/projects" / name


def price(model, prompt):
    rates = PRICES.get(model or "", PRICE)
    if model == "claude-haiku-5-5" and prompt > HAIKU_LONG_PROMPT:
        return {key: value * 5 for key, value in rates.items()}
    return rates


def usd(usage, model=None):
    detail = usage.get("cache_creation") or {}
    write_1h = detail.get("ephemeral_1h_input_tokens", 0)
    write_5m = detail.get("ephemeral_5m_input_tokens", 0) if detail else usage.get("cache_creation_input_tokens", 0)
    tokens = {"input": usage.get("input_tokens", 0), "output": usage.get("output_tokens", 0),
              "read": usage.get("cache_read_input_tokens", 0), "write_5m": write_5m, "write_1h": write_1h}
    rates = price(model, context(usage))
    return sum(tokens[key] * rates[key] for key in rates) / 1e6


def context(usage):
    return (usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0))


def span(path):
    stamps = [event["timestamp"] for event in events(path) if event.get("timestamp")]
    return (stamps[0], stamps[-1]) if stamps else ("", "")


def requests_of(path, claimed):
    """(usage, model) per request of one transcript, each request once across transcripts."""
    requests, order = {}, []
    for event in events(path):
        message = event.get("message")
        if event.get("type") != "assistant" or not isinstance(message, dict):
            continue
        request = event.get("requestId") or message.get("id")
        if request and message.get("usage") and (request in requests or request not in claimed):
            if request not in requests:
                claimed.add(request)
                order.append(request)
            requests[request] = (message["usage"], message.get("model"))
    return [requests[request] for request in order]


def subagents(path, claimed):
    """Requests of the subagents a session started, from <session>/subagents/*.jsonl."""
    found = []
    for transcript in sorted((path.parent / path.stem / "subagents").glob("*.jsonl")):
        found.extend(requests_of(transcript, claimed))
    return found


def session(path, claimed=None):
    """Cost one transcript; requests already in `claimed` belong to an earlier session."""
    claimed = set() if claimed is None else claimed
    requests, order, turn_end, start = {}, [], None, None
    for event in events(path):
        start = start or event.get("timestamp")
        message = event.get("message")
        if event.get("type") != "assistant" or not isinstance(message, dict):
            continue
        request = event.get("requestId") or message.get("id")
        if request and message.get("usage") and (request in requests or request not in claimed):
            if request not in requests:
                claimed.add(request)
                order.append(request)
            requests[request] = message["usage"]
        for item in message.get("content") or []:
            command = (item.get("input") or {}).get("command", "") if isinstance(item, dict) else ""
            if turn_end is None and item.get("type") == "tool_use" and TURN_END.search(str(command)):
                turn_end = len(order)
    usages = [requests[request] for request in order]
    split = len(usages) if turn_end is None else turn_end
    turn, after = sum(usd(u) for u in usages[:split]), sum(usd(u) for u in usages[split:])
    nested = subagents(path, claimed)
    return {"session": path.stem[:8], "start": (start or "")[:16], "requests": len(usages),
            "turn_end_request": turn_end, "first_context": context(usages[0]) if usages else 0,
            "peak_context": max((context(u) for u in usages), default=0), "usd_turn": turn, "usd_after": after,
            "after_share": after / (turn + after) if turn + after else 0,
            "subagent_requests": len(nested),
            "subagent_tokens": sum(context(u) + u.get("output_tokens", 0) for u, _ in nested),
            "usd_subagents": sum(usd(u, model) for u, model in nested)}


def sessions(directory, limit):
    rows, claimed, paths = [], set(), []
    for path in Path(directory).glob("*.jsonl"):
        with open(path, encoding="utf-8") as stream:
            text = stream.read()
            mentioned = any(word in text for word in ("turn-start", "turn-claim", "contract_master preflight"))
        if mentioned and ran_turn_start(path):
            paths.append(path)
    for path in sorted(paths, key=lambda path: (span(path), path.name)):
        row = session(path, claimed)
        if row["requests"]:
            rows.append(row)
    rows.sort(key=lambda row: row["start"], reverse=True)
    return rows[:limit]


def thousands(value):
    return "{:.1f}K".format(value / 1000)


def table(rows):
    lines = ["| Session | Start | Requests (turn-end at) | First context | Peak context | $ turn | $ after | After share"
             " | Subagent requests | Subagent tokens | $ subagents |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append("| `{}` | {} | {} ({}) | {} | {} | {:.2f} | {:.2f} | {:.0%} | {} | {} | {:.2f} |".format(
            row["session"], row["start"], row["requests"], "-" if row["turn_end_request"] is None else row["turn_end_request"],
            thousands(row["first_context"]), thousands(row["peak_context"]), row["usd_turn"], row["usd_after"],
            row["after_share"], row.get("subagent_requests", 0), thousands(row.get("subagent_tokens", 0)),
            row.get("usd_subagents", 0)))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", type=Path, default=default_directory())
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.dir.is_dir():
        print("No transcript directory: " + str(args.dir), file=sys.stderr)
        return 1
    rows = sessions(args.dir, args.limit)
    print(json.dumps(rows, indent=2) if args.json else table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
