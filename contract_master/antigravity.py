"""Run Antigravity (`agy`) as the independent verifier with fixed, sandboxed flags.

The coordinator calls this instead of composing an `agy` command line. It finds the
D-Bus on which agy's keyring sign-in is reachable (the address changes when the Orca
serve session restarts), defers when the Gemini quota is nearly spent, and writes only
the structured verdict. It never records anything in the manager: the coordinator
passes the written verdict to `verify` or `review-verify`.
"""
import glob
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .contracts import ContractError

MODEL = "gemini-4-hydrogen-xhigh"
TIMEOUT = 2400
PROBE_TIMEOUT = 60
MIN_FIVE_HOUR_PERCENT = 10
FIVE_HOUR = re.compile(r"Five Hour Limit Remaining\s+(\d+)%")


def candidates():
    """D-Bus sockets that may carry the keyring: the user bus, then the user's /tmp buses."""
    uid = os.getuid()
    paths = ["/run/user/" + str(uid) + "/bus"]
    for path in sorted(glob.glob("/tmp/dbus-*")):
        try:
            if os.stat(path).st_uid == uid:
                paths.append(path)
        except OSError:
            continue
    return paths


def _env(path):
    return dict(os.environ, DBUS_SESSION_BUS_ADDRESS="unix:path=" + path)


def _probe(runner, argv, env):
    return runner(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=PROBE_TIMEOUT)


def find_bus(runner, paths):
    """The first bus on which `agy models` lists the verifier model; `agy models` uses no quota."""
    for path in paths:
        env = _env(path)
        try:
            listed = _probe(runner, ["agy", "models"], env)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if listed.returncode == 0 and MODEL in listed.stdout:
            return env
    raise ContractError("Antigravity is not signed in on any keyring bus: the owner signs in with agy "
                        "in an Orca terminal; never start a browser sign-in inside a coordinator turn")


def five_hour_percent(runner, env):
    """Remaining share of the five-hour limit, or None when `agy usage` cannot tell."""
    try:
        usage = _probe(runner, ["agy", "usage"], env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = FIVE_HOUR.search(usage.stdout or "")
    return int(match.group(1)) if match else None


def check_checkout(runner, checkout):
    """Refuse a checkout under the temp directory or with local changes; shared with codex-verify."""
    resolved, temp = Path(checkout).resolve(), Path(tempfile.gettempdir()).resolve()
    if resolved == temp or temp in resolved.parents:
        raise ContractError("Verification checkout must be outside the temp directory: " + checkout)
    status = runner(["git", "-C", checkout, "status", "--porcelain"], capture_output=True, text=True,
                    timeout=PROBE_TIMEOUT)
    if status.returncode != 0 or status.stdout.strip():
        raise ContractError("Verification checkout must be a clean git checkout: " + checkout)


def run(checkout, prompt_file, schema, output, runner=subprocess.run, paths=None):
    check_checkout(runner, checkout)
    env = find_bus(runner, candidates() if paths is None else paths)
    remaining = five_hour_percent(runner, env)
    if remaining is not None and remaining < MIN_FIVE_HOUR_PERCENT:
        return {"outcome": "deferred",
                "reason": "Antigravity five-hour quota at " + str(remaining) + "%; verify in the next turn"}
    schema = Path(schema).resolve()
    settings = json.dumps({"permissions": {"allow": ["read_file(" + str(Path(checkout).resolve()) + ")"]}})
    argv = ["agy", "--sandbox", "--model", MODEL, "--output-format", "json", "--json-schema", str(schema),
            "--settings", settings, "--print=" + Path(prompt_file).read_text()]
    try:
        completed = runner(argv, cwd=checkout, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ContractError("Antigravity did not finish within " + str(TIMEOUT) + " seconds") from None
    status = runner(["git", "-C", checkout, "status", "--porcelain"], capture_output=True, text=True,
                    timeout=PROBE_TIMEOUT)
    if status.returncode != 0 or status.stdout.strip():
        raise ContractError("Antigravity changed the verification checkout: " + checkout)
    try:
        result = json.loads(completed.stdout)
    except (TypeError, ValueError):
        raise ContractError("Antigravity returned no JSON (exit " + str(completed.returncode) + ")") from None
    error = str(result.get("error") or "")
    if result.get("status") != "SUCCESS":
        if "quota" in error.lower():
            return {"outcome": "deferred", "reason": "Antigravity quota: " + error[:200]}
        raise ContractError("Antigravity failed: " + (error[:200] or "status " + str(result.get("status"))))
    denied = result.get("denied_actions")
    if isinstance(denied, list) and denied:
        actions = [str(item.get("action")) if isinstance(item, dict) else str(item) for item in denied]
        raise ContractError("Antigravity denied tools: " + ", ".join(actions))
    verdict = result.get("structured_output")
    if not isinstance(verdict, dict) or "verdict" not in verdict:
        raise ContractError("Antigravity returned no structured verdict")
    Path(output).write_text(json.dumps(verdict, indent=2) + "\n")
    return {"outcome": "verdict", "verdict": verdict["verdict"], "conversation_id": result.get("conversation_id"),
            "output": str(output)}
