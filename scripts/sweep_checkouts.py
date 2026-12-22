#!/usr/bin/env python3
"""Remove finished task checkouts, and list what was kept and which workspaces sit idle.

Design: docs/plans/sweepie.md, docs/adr/0002-scripted-checkout-removal.md. Reports only unless --delete is given.
A checkout is removed only when the manager's record shows its work finished, GitHub holds every commit in it,
nothing in it is uncommitted or in use, and no file in it changed for 7 days. Anything that cannot be checked is
kept. The result goes to sweep-result.json in the state directory, which `bot_precheck.py ops` reports.

    python3 scripts/sweep_checkouts.py [--delete]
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contract_master.antigravity import candidates  # noqa: E402

CHECKOUTS = Path.home() / "orca/workspaces/contract-master-tasks"
DEFAULT_STATE = Path.home() / ".local/state/contract-master"
RESULT = "sweep-result.json"
DAY = 86400
QUIET_DAYS = 7
IDLE_DAYS = 14
FINISHED_TASK = ("done", "superseded")
FINISHED_REVIEW = ("done", "closed")
COMMIT_KEYS = ("output_commit", "accepted_commit", "merged_commit", "reviewed_commit", "head_sha", "commit")
REGENERABLE = ("__pycache__", "node_modules", "dist")
SHA = re.compile(r"[0-9a-f]{40}")
SLUG = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$")
SAFE_GIT = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]


class Keep(Exception):
    """Why a checkout stays."""


def run_command(argv):
    return subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=120, check=True).stdout


def result_of(run, argv):
    data = json.loads(run(argv))
    if not data.get("ok"):
        raise RuntimeError("command failed: " + " ".join(argv[:4]))
    return data["result"]


def orca():
    return shutil.which("orca") or str(Path.home() / ".config/orca/cli/bin/orca")


def git(path, *args):
    return subprocess.run(SAFE_GIT + ["-C", str(path), *args], capture_output=True, text=True, timeout=600,
                          check=True).stdout


def github_url(slug):
    return "https://github.com/" + slug + ".git"


def sign_in(runner=subprocess.run, paths=None):
    """Use the D-Bus whose keyring holds a working GitHub login: a timer starts without Orca's own bus."""
    for path in candidates() if paths is None else paths:
        address = "unix:path=" + path
        try:
            done = runner(["gh", "auth", "status", "--hostname", "github.com"], capture_output=True, timeout=60,
                          env=dict(os.environ, DBUS_SESSION_BUS_ADDRESS=address))
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
            return
    raise RuntimeError("no keyring bus has a working GitHub login")


def process_directories():
    """The working directory of every process this user can see."""
    found = set()
    for link in Path("/proc").glob("[0-9]*/cwd"):
        try:
            found.add(os.readlink(link))
        except OSError:
            pass
    return found


def commits(value, keys=None):
    """Commit ids in a record: only those under `keys`, or every one when `keys` is None."""
    if isinstance(value, dict):
        found = set()
        for key, item in value.items():
            if isinstance(item, str):
                if (keys is None or key in keys) and SHA.fullmatch(item):
                    found.add(item)
            else:
                found |= commits(item, keys)
        return found
    if isinstance(value, list):
        return set().union(*[commits(item, keys) for item in value]) if value else set()
    return set()


def read_records(run, registry):
    """Every task and governance record as (finished, repository slug, workspace path, record)."""
    repositories = json.loads(Path(registry).read_text())["repositories"]
    manager = [sys.executable, "-m", "contract_master", "--registry", str(registry)]
    records = []
    for summary in result_of(run, manager + ["tasks"]):
        task = result_of(run, manager + ["show", summary["id"]])
        url = (task.get("policy") or {}).get("url") or repositories.get(task["issue"]["repo_id"], {}).get("url")
        match = SLUG.search(url or "")
        records.append((task["phase"] in FINISHED_TASK, match and match.group(1), task.get("workspace"), task))
    for review in result_of(run, manager + ["review-list"]):
        records.append((review["phase"] in FINISHED_REVIEW, review["repo"], None, review))
    return records


def repository_of(path, records):
    """The repository of the finished record this checkout belongs to; Keep when there is none."""
    mine = [record for record in records if record[2] == str(path)]
    if not mine:
        head = git(path, "rev-parse", "HEAD").strip()
        if not any(head in commits(record[3]) for record in records if not record[0]):
            mine = [record for record in records if record[0] and head in commits(record[3], COMMIT_KEYS)]
    if not mine:
        raise Keep("no record of finished or unfinished work names it")
    if not all(record[0] for record in mine):
        raise Keep("work not finished: " + ", ".join(sorted({record[3]["phase"] for record in mine if not record[0]})))
    slugs = {record[1] for record in mine}
    if len(slugs) != 1 or None in slugs:
        raise Keep("its repository is not known")
    return slugs.pop()


def newest_change(path, skip=".git"):
    """The last change to a working file or a local Git log. `git status` and `git fetch` touch the rest of .git."""
    newest = os.lstat(path).st_mtime

    def fail(error):
        raise error

    for directory, names, files in os.walk(path, onerror=fail):
        names[:] = [name for name in names if name != skip]
        for name in names + files:
            newest = max(newest, os.lstat(os.path.join(directory, name)).st_mtime)
    logs = os.path.join(path, ".git", "logs")
    return max(newest, newest_change(logs, skip="remotes")) if os.path.isdir(logs) else newest


def within(path, parent):
    return path == parent or path.startswith(parent + os.sep)


def check_clean(path):
    for line in git(path, "status", "--porcelain", "--ignored", "--untracked-files=all").splitlines():
        if not line.startswith("!! "):
            raise Keep("uncommitted or untracked work")
        parts = line[3:].strip('"').rstrip("/").split("/")
        if not any(part in REGENERABLE or part.endswith((".egg-info", ".tsbuildinfo")) for part in parts):
            raise Keep("ignored file that may not be regenerable: " + line[3:])
    if (path / ".gitmodules").exists():
        raise Keep("has submodules, which are not checked")


class GitHub:
    """One throwaway copy of each repository's GitHub branches and pull requests, fetched once per run."""

    def __init__(self, directory, remote):
        self.directory, self.remote, self.copies = Path(directory), remote, {}

    def copy(self, slug):
        if slug not in self.copies:
            path = self.directory / str(len(self.copies))
            git(self.directory, "init", "-q", "--bare", str(path))
            git(path, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
                "fetch", "-q", "--no-tags", self.remote(slug),
                "+refs/heads/*:refs/remotes/branch/*", "+refs/pull/*/head:refs/remotes/pull/*")
            self.copies[slug] = path
        return self.copies[slug]

    def holds(self, slug, commit):
        try:
            return bool(git(self.copy(slug), "for-each-ref", "--count=1", "--contains", commit).strip())
        except subprocess.CalledProcessError:
            if slug not in self.copies:
                raise  # the fetch failed: that says nothing about the commit
            return False


def check_published(path, slug, github):
    tips = {git(path, "rev-parse", "HEAD").strip()}
    for line in git(path, "for-each-ref", "--format=%(refname) %(objectname) %(*objectname)").splitlines():
        name, *ids = line.split()
        if name == "refs/stash":
            raise Keep("has a stash")
        if not name.startswith("refs/remotes/"):
            tips.add(ids[-1])
    missing = sorted(tip for tip in tips if not github.holds(slug, tip))
    if missing:
        raise Keep("commit not on GitHub: " + missing[0][:12])


def borrowed(paths):
    """Object directories that some repository borrows from another."""
    found = []
    for path in paths:
        alternates = Path(path) / ".git/objects/info/alternates"
        if alternates.is_file():
            found.extend(os.path.realpath(line) for line in alternates.read_text().splitlines() if line)
    return found


def hide(run, project_ids):
    """Take removed checkouts out of Orca's sidebar; Orca has no command that forgets a project."""
    try:
        for project_id in project_ids:
            result_of(run, [orca(), "repo", "hide", "--repo", "id:" + project_id, "--json"])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False
    return True


def sweep(run, args, now, remote, busy, outcome):
    records = read_records(run, args.registry)
    rows = result_of(run, [orca(), "worktree", "ps", "--limit", "1000", "--json"])
    if rows.get("truncated"):
        raise RuntimeError("Orca cut its workspace list short, so live terminals cannot be ruled out")
    live = [row["path"] for row in rows["worktrees"]
            if row.get("liveTerminalCount") or row.get("unverifiableTerminalCount") or row.get("agents")]
    projects = result_of(run, [orca(), "repo", "list", "--json"])["repos"]
    known = {row["path"] for row in rows["worktrees"]} | {project["path"] for project in projects}
    root = Path(args.root).resolve()
    checkouts = sorted(path for path in root.iterdir() if path.is_dir() and not path.is_symlink())
    with tempfile.TemporaryDirectory() as directory:
        github = GitHub(directory, remote)
        for path in checkouts:
            name = str(path)
            try:
                if not (path / ".git").is_dir():
                    raise Keep("not a full clone")
                if now - newest_change(path) < QUIET_DAYS * DAY:
                    raise Keep("changed in the last {} days".format(QUIET_DAYS))
                if any(within(used, name) for used in busy()) or any(within(used, name) for used in live):
                    raise Keep("in use by a process or terminal")
                if any(within(used, name) for used in borrowed(known.union(map(str, checkouts)))):
                    raise Keep("another checkout borrows its objects")
                if (path / ".git/worktrees").is_dir() and any((path / ".git/worktrees").iterdir()):
                    raise Keep("has a linked worktree elsewhere")
                slug = repository_of(path, records)
                check_clean(path)
                check_published(path, slug, github)
                if not args.delete:
                    outcome["removable"].append(name)
                    continue
                shutil.rmtree(path)
                outcome["removed"].append(name)
                if not hide(run, [project["id"] for project in projects if project["path"] == name]):
                    outcome["not_hidden"].append(name)
            except Keep as reason:
                outcome["kept"][name] = str(reason)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                outcome["kept"][name] = "could not check or remove: " + type(error).__name__
    for path in sorted(known):
        if within(path, str(root)) or not os.path.isdir(path):
            continue
        try:
            if now - newest_change(path) >= IDLE_DAYS * DAY:
                outcome["idle"].append(path)
        except OSError:
            pass  # unreadable: not listed, and nothing is ever done to a workspace anyway


def main(argv=None, run=None, now=None, remote=None, busy=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--delete", action="store_true", help="remove what passes every check")
    parser.add_argument("--root", default=str(CHECKOUTS))
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE))
    parser.add_argument("--registry", default=str(ROOT / "config/registry.json"))
    args = parser.parse_args(argv)
    now = time.time() if now is None else now
    outcome = {"ran_at": now, "delete": args.delete, "error": None,
               "removable": [], "removed": [], "not_hidden": [], "kept": {}, "idle": []}
    try:
        if remote is None:
            sign_in()
        sweep(run or run_command, args, now, remote or github_url, busy or process_directories, outcome)
    except Exception as error:  # noqa: BLE001 - the failure must reach the result file for Sweepie to report
        outcome["error"] = repr(error)
    state = Path(args.state_dir)
    state.mkdir(parents=True, exist_ok=True)
    temporary = state / (RESULT + ".tmp")
    temporary.write_text(json.dumps(outcome, indent=1) + "\n")
    temporary.replace(state / RESULT)
    print(json.dumps({key: len(value) if isinstance(value, (list, dict)) else value
                      for key, value in outcome.items()}))
    return 1 if outcome["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
