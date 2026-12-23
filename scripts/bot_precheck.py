#!/usr/bin/env python3
"""Orca precheck for the Sweepie and PR desk bots: start the agent only when findings change (read-only).

Design: docs/plans/bot-precheck.md. Exit 0 starts the agent, exit 1 skips the run. Findings are short strings
without timestamps, compared with the last run's set in a state file. A new finding wakes the bot, and so does a
resolved one, except `merged:` findings, which only age out. `ops` also wakes on the first run on or after 08:00
Singapore time each day, for the daily summary. `ops` also validates the coordinator host (RH3) Orca version
and reports every Orca skill that `orca skills update --dry-run` would change there, and asks alma-worker for its
status only: unreachable, a version other than RH3's, or one other than the pve-orchenv pin is a finding. So is an
RH3 version that did not come through the upgrade gate. RH1 is
retired from monitoring and is never contacted. Any error prints the reason and exits 0, leaving the state file as it was: a broken check wakes the bot rather than hiding a problem.

    python3 scripts/bot_precheck.py ops|prs [--state-dir DIR]
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
COORDINATOR = "c0e63d16-c147-40b2-bb1b-5698891f2ff0"
STALE_SECONDS = 26 * 3600
QUIET_RUNS = ("completed", "running", "dispatched", "skipped_precheck")
FINE = ("SUCCESS", "NEUTRAL", "SKIPPED")
SWEEP_SECONDS = 12 * 24 * 3600  # scripts/sweep_checkouts.py runs on the 1st, 11th and 21st: 11 days at most
BOTS = ("coderabbitai",)
ZONE = ZoneInfo("Asia/Singapore")
DAILY_HOUR = 8
DEFAULT_STATE = Path.home() / ".local/state/contract-master"
BUDGET_SECONDS = 100  # under the automation's --precheck-timeout 120: Orca skips a run whose precheck times out
COMMAND_SECONDS = 50
SKILLS_DRY_RUN = "skills update --all --dry-run --json"
VERSION = re.compile(r"\d+\.\d+\.\d+")
WORKER = "alma-worker"
PVE_ORCHENV = ROOT.parent / "pve-orchenv"
WORKER_PIN = "origin/main:ansible/roles/worker_host/vars/main.yml"
PIN_LINE = re.compile(r"^worker_host_orca_version:.*$", re.MULTILINE)


def orca():
    return shutil.which("orca") or "/home/d3/.config/orca/cli/bin/orca"


def run_command(argv, deadline, text=False):
    """Run one read-only command and return its JSON, unwrapping {"ok": true, "result": ...}, or its stdout if `text`.

    `deadline` is a time.monotonic() value; a command never runs past it, so the script fails (and wakes the bot)
    before Orca's precheck timeout, which would skip the run instead.
    """
    remaining = deadline - time.monotonic()
    if remaining < 1:
        raise TimeoutError("precheck time budget spent before: " + " ".join(argv[:4]))
    try:
        done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=min(COMMAND_SECONDS, remaining),
                              check=True)
    except subprocess.TimeoutExpired as exc:
        if remaining < COMMAND_SECONDS:  # the budget ran out, which says nothing about the command's target
            raise TimeoutError("precheck time budget spent during: " + " ".join(argv[:4])) from exc
        raise
    if text:
        return done.stdout
    data = json.loads(done.stdout)
    if isinstance(data, dict) and "ok" in data:
        if not data["ok"]:
            raise RuntimeError(" ".join(argv[:4]) + ": " + done.stdout[:300])
        return data["result"]
    return data


def ops_findings(run, now):
    manager = [sys.executable, "-m", "contract_master"]
    found = {"doctor:" + str(blocker) for blocker in run(manager + ["doctor"])["blockers"]}
    brief = run(manager + ["turn-brief"])
    if not brief.get("complete"):
        found.add("brief:incomplete")
    for task in brief.get("tasks") or []:
        finding = "task:{}:{}:a{}".format(task["id"], task.get("phase"), task.get("attempt"))
        finding += ":blocked" if task.get("blocked") else ""
        found.add(finding + (":replan" if task.get("needs_replan") else ""))
    for review in brief.get("reviews") or []:
        found.add("review:{}:{}:{}".format(review.get("key"), review.get("phase"), (review.get("head_sha") or "")[:12]))
    if brief.get("spool"):
        found.add("spool:" + str(len(brief["spool"])))
    if not run([orca(), "automations", "show", COORDINATOR, "--json"])["automation"].get("enabled"):
        found.add("coordinator:disabled")
    runs = run([orca(), "automations", "runs", "--id", COORDINATOR, "--limit", "1", "--json"])["runs"]
    started = runs[0].get("scheduledFor") or runs[0].get("createdAt") or 0 if runs else 0
    if now - started / 1000 > STALE_SECONDS:
        found.add("coordinator:stale")
    if runs and runs[0].get("status") not in QUIET_RUNS:
        found.add("coordinator:" + str(runs[0].get("status")))
    return found


def versions(output, count):
    found = [match.group(0) for match in map(VERSION.search, output.splitlines()) if match]
    if len(found) != count:
        raise ValueError("expected {} Orca versions, got: {!r}".format(count, output[:200]))
    return found


def skill_findings(host, plan):
    found = {"skills:{}:{}:not-installed".format(host, name) for name in plan.get("notInstalled") or []}
    for skill in plan["plan"]["skills"]:
        found.update("skills:{}:{}:{}".format(host, skill["name"], op["kind"])
                     for op in skill["ops"] if op["kind"] != "keep")
    return found


def worker_findings(run, rh3):
    """Compare alma-worker's Orca version with RH3 and with the pve-orchenv pin (read-only).

    The pin comes from the local pve-orchenv checkout's `origin/main`, as last fetched; without one it is not compared.
    """
    try:
        runtime = run([orca(), "status", "--environment", WORKER, "--json"])["runtime"]
    except (subprocess.SubprocessError, RuntimeError):
        return {"orca:" + WORKER + ":unreachable"}
    if not runtime.get("reachable"):
        return {"orca:" + WORKER + ":unreachable"}
    worker = versions(str(runtime.get("appVersion")), 1)[0]
    found = set()
    if worker != rh3:
        found.add("orca:skew:rh3={},{}={}".format(rh3, WORKER, worker))
    try:
        pins = run(["git", "-C", str(PVE_ORCHENV), "show", WORKER_PIN], text=True)
    except subprocess.CalledProcessError:
        return found
    pin = versions("\n".join(PIN_LINE.findall(pins)), 1)[0]
    if worker != pin:
        found.add("orca:pin:{}={},pve-orchenv={}".format(WORKER, worker, pin))
    return found


def gated_version(state):
    """The last version RH3 was upgraded to through the gate; a state from before D3S-312 names it only when `done`."""
    if "gated" in state:
        return state["gated"]
    return state["target"] if state.get("outcome") == "done" else None


def upgrade_findings(path, run):
    """Report the upgrade gate's last outcome (scripts/orca_upgrade_gate.py) until it is `done`, and an RH3 version
    that did not come through the gate (D3S-312).

    While the coordinator is frozen for a version, that version is the swap in progress: an ungated install of the same
    one then looks alike, but the unfinished outcome is reported and needs a person anyway.
    """
    if not path.exists():
        return set()
    state = json.loads(path.read_text())
    found = set() if state["outcome"] == "done" else {"upgrade:{}:{}".format(state["target"], state["outcome"])}
    gated, rh3 = gated_version(state), versions(run([orca(), "--version"], text=True), 1)[0]
    if gated and rh3 not in (gated, state.get("frozen_for")):
        found.add("upgrade:ungated:rh3=" + rh3)
    return found


def sweep_findings(path, now):
    """Report the last checkout sweep (scripts/sweep_checkouts.py): failed, missed, or with lists that changed."""
    if not path.exists():
        return {"sweep:never-ran"}
    result = json.loads(path.read_text())
    found = set()
    if now - result["ran_at"] > SWEEP_SECONDS:
        found.add("sweep:missed")
    if result["error"]:
        return found | {"sweep:failed"}
    if result["not_hidden"]:
        found.add("sweep:not-hidden:" + str(len(result["not_hidden"])))
    lists = json.dumps([result[key] for key in ("removable", "removed", "kept", "idle")]
                       + [result.get("workspaces", {})], sort_keys=True)
    found.add("sweep:list:" + hashlib.sha256(lists.encode()).hexdigest()[:12])
    return found


def host_findings(run):
    """Report RH3's pending skill updates and alma-worker's version drift (read-only); RH1 is retired."""
    rh3 = versions(run([orca(), "--version"], text=True), 1)[0]
    return skill_findings("rh3", run([orca()] + SKILLS_DRY_RUN.split())) | worker_findings(run, rh3)


def check_state(item):
    """'failed', 'pending' or None for one statusCheckRollup item (CheckRun or StatusContext)."""
    if item.get("__typename") == "StatusContext" or "state" in item and "status" not in item:
        state = item.get("state")
        return None if state in FINE else "pending" if state in ("PENDING", "EXPECTED") else "failed"
    if item.get("status") != "COMPLETED":
        return "pending"
    return None if item.get("conclusion") in FINE else "failed"


def prs_findings(run, repos):
    found = set()
    for repo in repos:
        gh = ["gh", "pr", "list", "--repo", repo]
        for pr in run(gh + ["--state", "open", "--json", "number,headRefOid,statusCheckRollup,latestReviews"]):
            states = {check_state(item) for item in pr.get("statusCheckRollup") or []}
            worst = "failed" if "failed" in states else "pending" if "pending" in states else None
            if worst:
                found.add("pr:{}#{}:{}:{}".format(repo, pr["number"], pr["headRefOid"][:12], worst))
            for review in pr.get("latestReviews") or []:
                login = (review.get("author") or {}).get("login", "")
                human = not login.endswith("[bot]") and login not in BOTS
                if human and review.get("state") == "CHANGES_REQUESTED":
                    found.add("pr:{}#{}:changes-requested".format(repo, pr["number"]))
        merged = run(gh + ["--state", "merged", "--search", "head:task/", "--json", "number", "--limit", "10"])
        found.update("merged:{}#{}".format(repo, pr["number"]) for pr in merged)
    return found


def repos(registry_path):
    return sorted(json.loads(Path(registry_path).read_text())["repositories"])


def decide(mode, findings, state, now):
    """Return (wake, new_state). `state` is None on the first run."""
    local = datetime.fromtimestamp(now, ZONE)
    today = local.strftime("%Y-%m-%d")
    previous = set((state or {}).get("findings", []))
    daily = (state or {}).get("daily")
    resolved = {finding for finding in previous - findings if not finding.startswith("merged:")}
    daily_due = mode == "ops" and local.hour >= DAILY_HOUR and daily != today
    wake = state is None or bool(findings - previous) or bool(resolved) or daily_due
    if daily_due:
        daily = today
    return wake, {"findings": sorted(findings), "daily": daily}


def main(argv=None, run=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode")
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE))
    try:
        args = parser.parse_args(argv)
        if args.mode not in ("ops", "prs"):
            raise ValueError("unknown mode " + repr(args.mode))
        deadline = time.monotonic() + BUDGET_SECONDS
        run = run or (lambda argv, text=False: run_command(argv, deadline, text))
        now = time.time() if now is None else now
        path = Path(args.state_dir) / ("bot-precheck-" + args.mode + ".json")
        state = json.loads(path.read_text()) if path.exists() else None
        if args.mode == "ops":
            findings = ops_findings(run, now) | host_findings(run)
            findings |= upgrade_findings(Path(args.state_dir) / "orca-upgrade.json", run)
            findings |= sweep_findings(Path(args.state_dir) / "sweep-result.json", now)
        else:
            findings = prs_findings(run, repos(ROOT / "config/registry.json"))
        wake, new_state = decide(args.mode, findings, state, now)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(new_state, indent=1) + "\n")
        temporary.replace(path)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - any failure must wake the bot, never skip
        print("bot_precheck: waking the bot after an error: " + repr(exc), file=sys.stderr)
        return 0
    print(json.dumps({"wake": wake, "findings": new_state["findings"]}))
    return 0 if wake else 1


if __name__ == "__main__":
    sys.exit(main())
