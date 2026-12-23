#!/usr/bin/env python3
"""Gate around the OrcaUP swap of Orca on RH3: safety checks, coordinator freeze and unfreeze (D3S-192).

Design: docs/plans/host-maintenance-bot.md, Part A2. The swap itself (checksum, backup, install, health check,
rollback) stays in OrcaUP's root script; this one never changes Orca and only asks alma-worker for its state.

    check --target V         print every reason not to upgrade RH3 to V; changes nothing
    freeze --target V        check, disable the coordinator automation, check again; exit 0 means swap now
    unfreeze --target V      prove RH3 is healthy on V, then enable the coordinator; otherwise it stays frozen
    record-probe DISPATCH    record a passed alma-worker probe Dispatch, read from read-only sources

Exit 0 only on success; every doubt, including an unreadable answer, is a refusal (exit 1). Run `freeze` and
`unfreeze` as d3 from the swap's own systemd unit: an Orca worker that ran them would count as active work.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot_precheck as precheck  # noqa: E402

COORDINATOR, WORKER = precheck.COORDINATOR, precheck.WORKER
BUDGET_SECONDS = 600
RESTORE_SECONDS = 60  # per command that puts the coordinator back, however long the checks took
MIN_FREE_BYTES = 2 * 1024 ** 3  # the AppImage twice (about 600 MB) plus the state backup
MAX_PAGES = 50
FINISHED_RUNS = ("completed", "failed", "dispatch_failed", "cancelled", "canceled")
BUSY_PHASES = ("implementing", "verifying", "awaiting_review")
PIN_REPO = "repos/d3hl/pve-orchenv/"
PIN_PATH = "ansible/roles/worker_host/vars/main.yml"
# Every outcome this gate saves, and whether the coordinator then counts as frozen by this gate.
FROZEN_AFTER = {"refused": False, "frozen": True, "failed": True, "done": False}
TARGET = re.compile(r"\d+\.\d+\.\d+")
DISPATCH = re.compile(r"ctx_[0-9a-f]+")
UNREADABLE = (subprocess.SubprocessError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
              IndexError)


class Refused(Exception):
    pass


def one_version(text):
    return precheck.versions(str(text), 1)[0]


def moment(text):
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("time without a zone: " + text)
    return value


class Gate:
    def __init__(self, run, restore, free, directory):
        self.run, self.restore, self.free = run, restore, free
        self.state_path = directory / "orca-upgrade.json"
        self.probe_path = directory / "alma-worker-probe.json"
        self.isolation = directory / "probe-isolation"

    def orca(self, *args, text=False):
        return self.run([precheck.orca(), *args], text=text)

    def manager(self, command):
        return self.run([sys.executable, "-m", "contract_master", command])

    # Checks: each returns a list of reasons; an exception becomes a reason in `reasons`.

    def turn(self):
        self.manager("turn-check")
        return []

    def runs(self):
        rows = [row for page in self.pages("automations", "runs", "--id", COORDINATOR) for row in page["runs"]]
        return ["coordinator run " + str(row["status"]) for row in rows
                if row["status"] not in FINISHED_RUNS and not str(row["status"]).startswith("skipped_")]

    def pages(self, *command):
        cursor = []
        for _ in range(MAX_PAGES):
            page = self.orca(*command, "--limit", "100", "--json", *cursor)
            yield page
            if not page.get("nextCursor"):
                return
            cursor = ["--cursor", page["nextCursor"]]
        raise ValueError("too many pages: " + " ".join(command[:2]))

    def worker_rows(self, *where):
        rows = []
        for page in self.pages("orchestration", "worker-list", *where):
            if page["scope"]["source"] != "all":
                raise ValueError("worker list is not for every Run")
            rows += page["workers"]
        return rows

    def unsettled(self, host, rows):
        """A reported result settles a Dispatch; a stopped or abandoned one needs proof of exit."""
        return ["worker {} on {} is {}/{}".format(row["dispatchId"], host, row["state"], row.get("liveness"))
                for row in rows if row["state"] not in ("succeeded", "failed")
                and not (row["state"] in ("stopped", "abandoned") and row.get("liveness") == "exited")]

    def remote_workers(self):
        return self.unsettled(WORKER, self.worker_rows("--on", WORKER))

    def local_workers(self):
        rows = self.worker_rows()
        if any(row.get("host") == WORKER for row in rows):
            # RH3 keeps copies of alma-worker's records without liveness; alma-worker's own row decides.
            known = {row["dispatchId"] for row in self.worker_rows("--on", WORKER)}
            rows = [row for row in rows if row.get("host") != WORKER or row["dispatchId"] not in known]
        return self.unsettled("rh3", rows)

    def doctor(self):
        return ["doctor: " + str(blocker) for blocker in self.manager("doctor")["blockers"]]

    def brief(self):
        brief = self.manager("turn-brief")
        reasons = [] if brief["complete"] is True else ["brief incomplete"]
        reasons += ["task {} is {}".format(task["id"], task["phase"]) for task in brief["tasks"]
                    if task["phase"] in BUSY_PHASES]
        return reasons + ["review {} is {}".format(review["key"], review["phase"]) for review in brief["reviews"]
                          if review["phase"] == "awaiting_merge"]

    def disk(self):
        free = self.free()
        return [] if free >= MIN_FREE_BYTES else ["low disk: {} bytes free".format(free)]

    def rh3(self, target):
        return ["rh3 already runs " + target] if one_version(self.orca("--version", text=True)) == target else []

    def worker_version(self):
        runtime = self.orca("status", "--environment", WORKER, "--json")["runtime"]
        return one_version(runtime["appVersion"]) if runtime["reachable"] is True else None

    def worker(self, target):
        version = self.worker_version()
        if version is None:
            return [WORKER + " unreachable"]
        return [] if version == target else ["{} runs {}, not {}".format(WORKER, version, target)]

    def pin(self):
        """The pve-orchenv pin on GitHub's main: (version, last commit of its file, that commit's time)."""
        commit = self.run(["gh", "api", PIN_REPO + "commits?path=" + PIN_PATH + "&sha=main&per_page=1"])[0]
        text = self.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                         PIN_REPO + "contents/" + PIN_PATH + "?ref=" + commit["sha"]], text=True)
        version = one_version("\n".join(precheck.PIN_LINE.findall(text)))
        return version, commit["sha"], moment(commit["commit"]["committer"]["date"])

    def probe(self, target):
        try:
            record = json.loads(self.probe_path.read_text())
            fields = {name: record[name] for name in ("passed", "app_version", "pin_version", "pin_commit")}
        except UNREADABLE:
            return ["probe record missing or unreadable"]
        wanted = {"passed": True, "app_version": target, "pin_version": target, "pin_commit": self.pin()[1]}
        return ["probe {} is {!r}, not {!r}".format(name, fields[name], value) for name, value in wanted.items()
                if fields[name] is not value and (value is True or fields[name] != value)]

    def reasons(self, checks):
        found = []
        for label, check, args in checks:
            try:
                found += check(*args)
            except UNREADABLE as exc:
                found.append(label + ": " + repr(exc)[:200])
        return found

    def check(self, target):
        return self.reasons([
            ("turn lease held or unreadable", self.turn, ()),
            ("coordinator runs unreadable", self.runs, ()),
            ("workers on rh3 unreadable", self.local_workers, ()),
            ("workers on " + WORKER + " unreadable", self.remote_workers, ()),
            ("doctor unreadable", self.doctor, ()), ("brief unreadable", self.brief, ()),
            ("disk unreadable", self.disk, ()), ("rh3 version unreadable", self.rh3, (target,)),
            (WORKER + " status unreadable", self.worker, (target,)),
            ("pve-orchenv pin unreadable", self.probe, (target,))])

    # State and the coordinator automation

    def state(self):
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def save(self, target, outcome, reasons=(), enabling=False):
        """`enabling`: this gate may have enabled the coordinator already, so a disabled one may be someone else's.

        `frozen_for` is the version the freeze was for, and `gated` the last one that finished: Sweepie reports any
        other version on RH3. After a rollback `unfreeze` names the restored version, which does not become gated.
        """
        try:
            before = self.state()
            gated, frozen_for = precheck.gated_version(before), before.get("frozen_for")
        except UNREADABLE:  # an unreadable state never stops a save
            gated = frozen_for = None
        if outcome == "frozen":
            frozen_for = target
        elif outcome == "done" and target == frozen_for:
            gated = target
        write(self.state_path, {"target": target, "outcome": outcome, "frozen": FROZEN_AFTER[outcome],
                                "enabling": enabling, "gated": gated,
                                "frozen_for": frozen_for if FROZEN_AFTER[outcome] else None, "reasons": list(reasons),
                                "at": datetime.now().astimezone().isoformat(timespec="seconds")})

    def refuse(self, target, outcome, reasons, enabling=False):
        """Save a refusal and return its reasons; a failed save is one more reason and never replaces them."""
        try:
            self.save(target, outcome, reasons, enabling)
        except OSError as exc:
            return reasons + ["this result was not saved: " + repr(exc)[:200]]
        return reasons

    def enabled(self, run=None):
        show = [precheck.orca(), "automations", "show", COORDINATOR, "--json"]
        return (run or self.run)(show)["automation"]["enabled"]

    def switch(self, run, flag):
        run([precheck.orca(), "automations", "edit", COORDINATOR, flag, "--json"])

    def disable(self):
        self.switch(self.run, "--disabled")
        if self.enabled() is not False:
            raise RuntimeError("coordinator automation did not become disabled")
        return []

    def enable(self):
        """Enable the coordinator: (confirmed enabled, whether it may have been enabled, the error if unconfirmed)."""
        error = None
        try:
            self.switch(self.restore, "--enabled")
        except UNREADABLE as exc:
            error = exc
        # Only a rejected edit surely changed nothing: after any other, a disabled one may be someone else's hold.
        rejected = isinstance(error, subprocess.CalledProcessError)
        try:
            enabled = self.enabled(self.restore)
        except UNREADABLE as exc:
            return False, True, error or exc
        return (enabled is True, enabled is not False or not rejected,
                error or RuntimeError("coordinator automation did not become enabled"))

    def freeze(self, target):
        state, enabled = self.state(), self.enabled()
        if not enabled:
            if not state.get("frozen"):
                raise Refused("coordinator is already disabled, and not by this gate")
            if state.get("enabling"):
                raise Refused("coordinator is already disabled, and maybe not by this gate")
            if state["target"] != target:
                raise Refused("coordinator is already frozen for " + state["target"])
            return self.check(target)
        reasons = self.check(target)
        if reasons:
            return self.refuse(target, "refused", reasons)
        self.save(target, "frozen")  # before the change, so an interrupted freeze can be undone
        # A turn may have started, or run to its end, since the first check.
        reasons = self.reasons([("coordinator not disabled", self.disable, ())]) or self.check(target)
        if not reasons:
            return []
        self.refuse(target, "failed", reasons, enabling=True)  # enable it even if this cannot be saved
        confirmed, enabling, error = self.enable()
        if confirmed:
            return self.refuse(target, "refused", reasons)
        reasons.append("coordinator may still be disabled, enable it by hand: " + repr(error)[:200])
        return self.refuse(target, "failed", reasons, enabling=enabling)

    def health(self, target):
        status = self.orca("status", "--json")
        runtime = status["runtime"]
        wanted = {"state": "ready", "connectionState": "connected", "appVersion": target}
        reasons = ["rh3 {} is {!r}, not {!r}".format(name, runtime.get(name), value)
                   for name, value in wanted.items() if runtime.get(name) != value]
        if status["graph"]["state"] != "ready":
            reasons.append("rh3 graph is " + str(status["graph"]["state"]))
        cli = one_version(self.orca("--version", text=True))
        return reasons + ([] if cli == target else ["rh3 CLI is {}, not {}".format(cli, target)])

    def unfreeze(self, target):
        state = self.state()
        if not state.get("frozen"):
            raise Refused("this gate did not freeze the coordinator")
        enabling = bool(state.get("enabling"))
        reasons = self.reasons([("rh3 status unreadable", self.health, (target,)),
                                ("doctor unreadable", self.doctor, ())])
        try:
            enabled = self.enabled()
        except UNREADABLE as exc:
            enabled = None
            reasons.append("coordinator unreadable, it may be enabled: " + repr(exc)[:200])
        if enabled is False and enabling:
            reasons.append("the coordinator is disabled, but this gate may have enabled it before, so someone else may "
                           "have disabled it; once nobody needs it disabled, enable it by hand and run unfreeze again")
        elif enabled and reasons:
            reasons.append("the coordinator is enabled")
        if reasons:
            return self.refuse(target, "failed", reasons, enabling=enabling or enabled is True)
        if not enabled:
            # Before the change, so a retry knows that the coordinator may have been enabled.
            self.save(target, "failed", ["unfreeze was interrupted"], enabling=True)
            confirmed, enabling, error = self.enable()
            if not confirmed:
                return self.refuse(target, "failed", [
                    "RH3 is healthy but the coordinator is not confirmed enabled; run unfreeze again: "
                    + repr(error)[:200]], enabling=enabling)
        try:
            self.save(target, "done")
        except OSError as exc:
            return ["the coordinator is enabled, but the result was not saved; run unfreeze again: " + repr(exc)[:200]]
        return []

    def record_probe(self, dispatch):
        if not DISPATCH.fullmatch(dispatch):
            raise Refused("not a Dispatch id: " + dispatch)
        result = json.loads((self.isolation / (dispatch + ".json")).read_text())
        local = self.orca("orchestration", "worker-show", "--dispatch", dispatch, "--json")
        remote = self.orca("orchestration", "worker-show", "--dispatch", dispatch, "--environment", WORKER, "--json")
        version = self.worker_version()
        pin_version, pin_commit, pinned_at = self.pin()
        proofs = {
            "isolation result is for this Dispatch on " + WORKER:
                result["dispatch_id"] == dispatch and result["environment"] == WORKER,
            "coordinator credentials were blocked": result["coordinator_credentials_blocked"] is True,
            "endpoint was up during the check": result["endpoint_reachable_from_rh3"] is True,
            "probe ran after the pin commit": moment(result["checked_at"]) >= pinned_at,
            "Dispatch succeeded on " + WORKER: local["dispatchId"] == remote["dispatchId"] == dispatch
                and local["server"] == WORKER and local["state"] == remote["state"] == "succeeded",
            "worker was released": remote["terminalState"] == "released",
            # The version seen during the probe, not only now: an upgrade may have come after the probe.
            WORKER + " ran the pinned version during the probe and runs it now":
                version is not None and result["app_version"] == version == pin_version,
        }
        reasons = ["not proven: " + name for name, proven in proofs.items() if not proven]
        if not reasons:
            write(self.probe_path, {
                "dispatch_id": dispatch, "passed": True, "finished_at": local["asOf"],
                "checked_at": result["checked_at"], "app_version": version, "pin_version": pin_version,
                "pin_commit": pin_commit})
        return reasons


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    # A temporary file of its own (created 0600), so two writers never publish each other's data.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(json.dumps(data, indent=1) + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main(argv=None, run=None, restore=None, free=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "freeze", "unfreeze", "record-probe"):
        command = commands.add_parser(name)
        command.add_argument("--state-dir", default=str(precheck.DEFAULT_STATE))
        if name == "record-probe":
            command.add_argument("dispatch")
        else:
            command.add_argument("--target", required=True)
    args = parser.parse_args(argv)
    deadline = time.monotonic() + BUDGET_SECONDS
    run = run or (lambda argv, text=False: precheck.run_command(argv, deadline, text))
    restore = restore or (
        lambda argv, text=False: precheck.run_command(argv, time.monotonic() + RESTORE_SECONDS, text))
    gate = Gate(run, restore, free or (lambda: shutil.disk_usage("/opt/orca").free), Path(args.state_dir))
    try:
        if args.command == "record-probe":
            reasons = gate.record_probe(args.dispatch)
        elif not TARGET.fullmatch(args.target):
            raise Refused("target is not a version: " + args.target)
        else:
            reasons = getattr(gate, args.command)(args.target)
    except Refused as exc:
        reasons = [str(exc)]
    except UNREADABLE as exc:
        reasons = [args.command + " stopped: " + repr(exc)[:200]]
    print(json.dumps({"ok": not reasons, "reasons": reasons}))
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
