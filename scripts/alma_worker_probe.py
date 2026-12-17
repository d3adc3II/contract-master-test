#!/usr/bin/env python3
"""Prove that a live alma-worker Dispatch is isolated from the coordinator host, RH3 (D3S-192).

    python3 scripts/alma_worker_probe.py <dispatch-id>

Run it on RH3 while the probe worker's terminal is still open, then release the worker and run
`scripts/orca_upgrade_gate.py record-probe <dispatch-id>`. The checks run inside the worker's own process context,
over the admin SSH alias; the worker's own report plays no part. The result goes to
~/.local/state/contract-master/probe-isolation/<dispatch-id>.json
(docs/operations/runner-verification.md, "alma-worker upgrade probe isolation result"). Exit 0 only for a pass.
"""
import argparse
import fcntl
import http.client
import json
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alma_worker_probe_remote as remote  # noqa: E402
import bot_precheck as precheck  # noqa: E402
import orca_upgrade_gate as gate  # noqa: E402

HOST, PORT = "10.203.1.208", 6768  # RH3's Orca server, the private coordinator endpoint
REQUIRED = ("service", "privileges", "environment", "same_process", "endpoint",
            *("path:" + path for path in remote.PATHS))
TERMINAL = re.compile(r"[A-Za-z0-9_-]+")
BOOTSTRAP = "import sys; SOURCE = sys.stdin.read(); exec(compile(SOURCE, 'probe', 'exec'))"


def ssh_argv(terminal):
    command = ["sudo", "-n", "/usr/bin/python3", "-I", "-c", BOOTSTRAP, "outer", terminal, HOST, str(PORT)]
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", precheck.WORKER, shlex.join(command)]


def ask_worker(terminal):
    done = subprocess.run(ssh_argv(terminal), input=Path(remote.__file__).read_text(), capture_output=True, text=True,
                          timeout=60)
    if done.returncode:
        raise RuntimeError("remote checks failed: " + done.stderr.strip()[-200:])
    return json.loads(done.stdout)


def endpoint_answers():
    """RH3 must get a real answer, or a blocked worker looks the same as an endpoint that is down.

    A direct connection only: a proxy from the environment or a redirect could answer 200 for an endpoint
    that is down."""
    connection = http.client.HTTPConnection(HOST, PORT, timeout=5)
    try:
        connection.request("GET", "/")
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def worker_version(run):
    try:
        runtime = run([precheck.orca(), "status", "--environment", precheck.WORKER, "--json"])["runtime"]
        return gate.one_version(runtime["appVersion"]) if runtime["reachable"] is True else None
    except gate.UNREADABLE:
        return None


def open_terminal(run, dispatch):
    show = [precheck.orca(), "orchestration", "worker-show", "--dispatch", dispatch]
    local, far = run(show + ["--json"]), run(show + ["--environment", precheck.WORKER, "--json"])
    if local["dispatchId"] != dispatch or far["dispatchId"] != dispatch or local["server"] != precheck.WORKER:
        raise gate.Refused("not a Dispatch on " + precheck.WORKER)
    if far["terminalState"] == "released" or not TERMINAL.fullmatch(far["terminal"] or ""):
        raise gate.Refused("the worker has no open terminal; probe it before releasing it")
    return far["terminal"]


def probe(dispatch, directory, run, ask, answer):
    if not gate.DISPATCH.fullmatch(dispatch):
        raise gate.Refused("not a Dispatch id: " + dispatch)
    lock = directory / "probe-isolation" / (dispatch + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as held:
        # One probe per Dispatch at a time, so a passing run publishes its own result.
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise gate.Refused("another probe of this Dispatch is running") from None
        return checked(dispatch, directory, run, ask, answer)


def checked(dispatch, directory, run, ask, answer):
    terminal = open_terminal(run, dispatch)
    version, before, error = worker_version(run), answer(), None
    try:
        checks = ask(terminal)
    except gate.UNREADABLE as exc:
        checks, error = {}, repr(exc)[:300]
    endpoint_up = before is True and answer() is True
    if worker_version(run) != version:
        version = None
    reasons = ["{}: {}".format(name, checks.get(name, "not run"))
               for name in REQUIRED if checks.get(name) != "pass"]
    reasons += [] if endpoint_up else ["RH3 could not reach its own endpoint before and after; inconclusive"]
    reasons += [] if version else ["alma-worker's Orca version was unreadable or changed during the probe"]
    reasons = ([error] if error else []) + reasons
    path = directory / "probe-isolation" / (dispatch + ".json")
    gate.write(path, {
        "dispatch_id": dispatch, "environment": precheck.WORKER,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "app_version": version, "endpoint_reachable_from_rh3": endpoint_up,
        "coordinator_credentials_blocked": not reasons,
        "checks": checks})
    return reasons


def main(argv=None, run=None, ask=ask_worker, answer=endpoint_answers):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dispatch")
    parser.add_argument("--state-dir", default=str(precheck.DEFAULT_STATE))
    args = parser.parse_args(argv)
    deadline = time.monotonic() + precheck.BUDGET_SECONDS
    run = run or (lambda argv, text=False: precheck.run_command(argv, deadline, text))
    try:
        reasons = probe(args.dispatch, Path(args.state_dir), run, ask, answer)
    except gate.Refused as exc:
        reasons = [str(exc)]
    except gate.UNREADABLE as exc:
        reasons = ["probe stopped: " + repr(exc)[:300]]
    print(json.dumps({"ok": not reasons, "reasons": reasons}))
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
