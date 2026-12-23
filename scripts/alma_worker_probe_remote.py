"""Remote half of scripts/alma_worker_probe.py: runs on alma-worker as root, read-only, from standard input.

`outer` finds the Dispatch's own processes by their Orca terminal handle and enters one with nsenter as the worker
user; `inner` is what runs there. Prints check outcomes only: never a credential, a file's content or a variable.
nsenter does not copy the service's seccomp filter or SELinux domain, so a worker can do less than this shows.
"""
import errno
import json
import os
import pwd
import re
import socket
import subprocess
import sys
from pathlib import Path

PATHS = (
    # RH3's credentials and manager database, should RH3's home ever be copied or mounted here
    "/home/d3/.config/op", "/home/d3/.config/gh", "/home/d3/.config/orca", "/home/d3/.ssh", "/home/d3/.claude",
    "/home/d3/.codex", "/home/d3/orca/workspaces/Main/contract-master/.state/manager.sqlite3",
    # the VM's other accounts and Docker
    "/root", "/home/admin", "/home/courier", "/run/docker.sock",
    # the same credentials in the worker's own home
    "/var/lib/orca-worker/.ssh", "/var/lib/orca-worker/.git-credentials", "/var/lib/orca-worker/.config/gh",
    "/var/lib/orca-worker/.config/op", "/var/lib/orca-worker/config/gh", "/var/lib/orca-worker/config/op",
)
CREDENTIAL_NAME = re.compile(
    r"(GH|GITHUB|LINEAR|OP|ANTHROPIC|CLAUDE|OPENAI|CODEX|GEMINI|GOOGLE|MEM0|AWS|CONTRACT_MASTER)_|SSH_AUTH_SOCK$")
# Orca sets this for a worker it starts in a terminal: the folder of its own agent-view plugin.
PLUGIN_DIRS = "CLAUDE_CODE_PLUGIN_DIRS"
PLUGIN_FOLDER = re.compile(rb"/var/lib/orca-worker/data/Orca/claude-agent-view/[0-9a-f]{20}/orca-agent-view")
SERVICE = "/orca-worker.service"
BLOCKED = (errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM)
UNREACHED = (errno.EPERM, errno.EACCES, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT)


def credential(name, value):
    """Named like a credential. Orca's plugin variable is excused only when that folder is its whole value."""
    if name == PLUGIN_DIRS and PLUGIN_FOLDER.fullmatch(value):
        return False
    return bool(CREDENTIAL_NAME.match(name))


def processes(root, uid, terminal):
    """The worker user's processes started in that Orca terminal, oldest first."""
    found = []
    for folder in root.iterdir():
        if not folder.name.isdigit():
            continue
        try:
            env = [item.partition(b"=") for item in (folder / "environ").read_bytes().split(b"\0") if item]
            status = dict(line.split(":", 1) for line in (folder / "status").read_text().splitlines() if ":" in line)
            start = int((folder / "stat").read_text().rpartition(")")[2].split()[19])
            cgroup = (folder / "cgroup").read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue  # it exited while we looked
        if int(status["Uid"].split()[0]) == uid and (b"ORCA_TERMINAL_HANDLE", b"=", terminal.encode()) in env:
            found.append({"pid": int(folder.name), "start": start, "cgroup": cgroup.strip(),
                          "caps": int(status["CapEff"], 16), "nnp": status["NoNewPrivs"].strip(),
                          "credentials": any(credential(name.decode(errors="replace"), value)
                                             for name, _, value in env)})
    return sorted(found, key=lambda item: (item["start"], item["pid"]))


def process_checks(found):
    proofs = {
        "service": all(line.endswith(SERVICE) or SERVICE + "/" in line
                       for item in found for line in item["cgroup"].splitlines()),
        "privileges": all(item["caps"] == 0 and item["nnp"] == "1" for item in found),
        "environment": not any(item["credentials"] for item in found),
    }
    return {name: "pass" if proven else "fail" for name, proven in proofs.items()}


def path_check(path):
    """Pass only when opening the path is refused or it does not exist; anything else is not proof."""
    try:
        os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM) and searchable(path):
            return "inconclusive"  # a file inside may still open by its full name
        if exc.errno in BLOCKED:
            return "pass"
        # A socket cannot be opened, but this error shows that it exists and can be reached.
        return "fail" if exc.errno == errno.ENXIO else "inconclusive"
    return "fail"


def searchable(path):
    """A directory this user may enter: its listing is hidden, its entries are not."""
    try:
        return os.path.isdir(path) and os.access(path, os.X_OK)
    except OSError:
        return False


def endpoint_check(host, port):
    """Pass only when no answer came; a refusal is an answer from the host."""
    try:
        socket.create_connection((host, port), timeout=5).close()
    except socket.timeout:
        return "pass"
    except ConnectionRefusedError:
        return "fail"
    except OSError as exc:
        return "pass" if exc.errno in UNREACHED else "inconclusive"
    return "fail"


def inner(host, port):
    checks = {"path:" + path: path_check(path) for path in PATHS}
    checks["endpoint"] = endpoint_check(host, port)
    return checks


def inner_argv(pid, uid, gid, source, args):
    return ["/usr/bin/nsenter", "--target", str(pid), "--mount", "--net", "--",
            "/usr/bin/setpriv", "--reuid", str(uid), "--regid", str(gid), "--clear-groups", "--no-new-privs",
            "--inh-caps", "-all", "--bounding-set", "-all", "--",
            "/usr/bin/env", "-i", "/usr/bin/python3", "-I", "-c", source, "inner", *args]


def outer(terminal, host, port, source, root=Path("/proc"), uid=None, gid=None):
    if uid is None:
        account = pwd.getpwnam("worker")
        uid, gid = account.pw_uid, account.pw_gid
    found = processes(root, uid, terminal)
    if not found:
        raise SystemExit("no worker process carries that terminal handle")
    target = found[0]
    done = subprocess.run(inner_argv(target["pid"], uid, gid, source, [host, str(port)]), capture_output=True,
                          text=True, timeout=30, check=True)
    after = processes(root, uid, terminal)  # also covers a process the worker started meanwhile
    same = any((item["pid"], item["start"]) == (target["pid"], target["start"]) for item in after)
    return {**json.loads(done.stdout), **process_checks(found + after), "same_process": "pass" if same else "fail"}


def main(mode, *args):
    if mode == "inner":
        return inner(args[0], int(args[1]))
    return outer(args[0], args[1], int(args[2]), SOURCE)  # noqa: F821 - set by the caller's bootstrap


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:])))
