"""Read-only parsing of Claude Code session transcripts (JSON lines).

Shared by `scripts/coordinator_cost.py` and the follow-up warning hook. A lease call counts only
when a Bash command ran `python3 -m contract_master turn-start|turn-claim|turn-end|preflight` as a
command (not a grep, a quote or text) and its result shows success: a lease ID for `turn-start`,
`"claimed": true` for `turn-claim` (the precheck's lease, counted as a start), `"released": true` for
`turn-end`, preflight's JSON or a background start for `preflight` (counted as a start).
"""
import json
import re

_COMMAND = r"(?:^|[;&|(\n])\s*(?:[\w./-]*/)?python3?\s+-m\s+contract_master\s+{}\b"
TURN_START = re.compile(_COMMAND.format("turn-start"))
TURN_CLAIM = re.compile(_COMMAND.format("turn-claim"))
TURN_END = re.compile(_COMMAND.format("turn-end"))
PREFLIGHT = re.compile(_COMMAND.format("preflight"))
LEASE = re.compile(r'"lease":\s*"[0-9a-f]{16,}"')
CLAIMED = re.compile(r'"claimed":\s*true\b')
RELEASED = re.compile(r'"released":\s*true\b')
# A turn opens with `preflight --hold` (docs/plans/preflight-idle-skip.md): it ran when its result
# is preflight's JSON or Claude Code's note that the command went to the background.
RAN_PREFLIGHT = re.compile(r'"idle":\s*(?:true|false)\b|^Command running in background with ID:')
SUCCESS = {"start": LEASE, "claim": CLAIMED, "end": RELEASED, "preflight": RAN_PREFLIGHT}


def events(path):
    """Every JSON object in the transcript; unreadable lines are skipped."""
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            event = _parse(line)
            if event is not None:
                yield event


def _parse(line):
    try:
        event = json.loads(line)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def _items(event):
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [item for item in content if isinstance(item, dict)] if isinstance(content, list) else []


def _kind(item):
    command = str((item.get("input") or {}).get("command", ""))
    if TURN_START.search(command):
        return "start"
    if TURN_CLAIM.search(command):
        return "claim"
    return "end" if TURN_END.search(command) else "preflight" if PREFLIGHT.search(command) else None


def lease_events(path):
    """Yield "start" or "end" for each successful lease call, in transcript order.

    Only lines naming `contract_master` or a pending call ID are parsed, which keeps a large
    transcript fast.
    """
    pending = {}
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            if "contract_master" not in line and not any(tool_id in line for tool_id in pending):
                continue
            event = _parse(line)
            for item in _items(event) if event else []:
                if item.get("type") == "tool_use" and _kind(item):
                    pending[str(item.get("id"))] = _kind(item)
                elif item.get("type") == "tool_result" and str(item.get("tool_use_id")) in pending:
                    kind = pending.pop(str(item.get("tool_use_id")))
                    output = item.get("content")
                    if SUCCESS[kind].search(output if isinstance(output, str) else json.dumps(output)):
                        yield "end" if kind == "end" else "start"


def ran_turn_start(path):
    """True when this transcript got a lease from `turn-start` or `turn-claim`, or ran `preflight`."""
    return "start" in lease_events(path)


def turn_ended(path):
    """True when this session's last successful lease call ended a turn it had started."""
    state = None
    for kind in lease_events(path):
        if kind == "start":
            state = "active"
        elif state:
            state = "ended"
    return state == "ended"
