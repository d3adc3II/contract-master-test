#!/usr/bin/env python3
"""Remove finished task checkouts and clean old workspaces, and list what was kept or sits idle.

Design: docs/plans/sweepie.md, docs/adr/0002-scripted-checkout-removal.md,
docs/adr/0003-scripted-workspace-cleanup.md. Reports only unless --delete (for task checkouts)
or --delete-workspaces (for non-root branch workspaces) is given.
A task checkout is removed only when the manager's record shows its work finished, GitHub holds every commit in it,
nothing in it is uncommitted or in use, and no file in it changed for 7 days. A non-root branch workspace is removed
only when it is clean (only regenerable ignored files), every local commit is on GitHub, nothing is in use, and it
either has a merged/closed PR untouched for 1+ day or no open PR untouched for 14+ days. Anything that cannot be
checked is kept. The result goes to sweep-result.json in the state directory, which `bot_precheck.py ops` reports.

    python3 scripts/sweep_checkouts.py [--delete] [--delete-workspaces] [--skip-repo NAME ...]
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
from typing import NamedTuple, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contract_master.antigravity import candidates  # noqa: E402

CHECKOUTS = Path.home() / "orca/workspaces/contract-master-tasks"
DEFAULT_STATE = Path.home() / ".local/state/contract-master"
RESULT = "sweep-result.json"
DAY = 86400
QUIET_DAYS = 7
WORKSPACE_FINISHED_DAYS = 1
IDLE_DAYS = 14
FINISHED_TASK = ("done", "superseded")
FINISHED_REVIEW = ("done", "closed")
FINISHED_PR = ("MERGED", "CLOSED")
COMMIT_KEYS = ("output_commit", "accepted_commit", "merged_commit", "reviewed_commit", "head_sha", "commit")
REGENERABLE = ("__pycache__", "node_modules", "dist")
SHA = re.compile(r"[0-9a-f]{40}")
SLUG = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$")
SAFE_GIT = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]


class Keep(Exception):
    """Why a checkout stays."""


class Record(NamedTuple):
    """One task or governance record of the manager."""
    finished: bool
    slug: Optional[str]
    checkout: Optional[str]  # the task's `workspace` field; governance records name no folder
    data: dict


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
    repositories = json.loads(Path(registry).read_text())["repositories"]
    manager = [sys.executable, "-m", "contract_master", "--registry", str(registry)]
    records = []
    for summary in result_of(run, manager + ["tasks"]):
        task = result_of(run, manager + ["show", summary["id"]])
        url = (task.get("policy") or {}).get("url") or repositories.get(task["issue"]["repo_id"], {}).get("url")
        match = SLUG.search(url or "")
        records.append(Record(task["phase"] in FINISHED_TASK, match and match.group(1), task.get("workspace"), task))
    for review in result_of(run, manager + ["review-list"]):
        records.append(Record(review["phase"] in FINISHED_REVIEW, review["repo"], None, review))
    return records


def repository_of(path, records):
    """The repository of the finished record this checkout belongs to; Keep when there is none."""
    mine = [record for record in records if record.checkout == str(path)]
    if not mine:
        head = git(path, "rev-parse", "HEAD").strip()
        if not any(head in commits(record.data) for record in records if not record.finished):
            mine = [record for record in records if record.finished and head in commits(record.data, COMMIT_KEYS)]
    if not mine:
        raise Keep("no record of finished or unfinished work names it")
    unfinished = sorted({record.data["phase"] for record in mine if not record.finished})
    if unfinished:
        raise Keep("work not finished: " + ", ".join(unfinished))
    slugs = {record.slug for record in mine}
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
            if name == skip:
                continue
            newest = max(newest, os.lstat(os.path.join(directory, name)).st_mtime)
    logs = git_logs_dir(path)
    return max(newest, newest_change(logs, skip="remotes")) if logs and os.path.isdir(logs) else newest


def git_logs_dir(path):
    """Return the local Git logs directory for a full clone or linked worktree, or None."""
    dot_git = os.path.join(path, ".git")
    if os.path.isdir(dot_git):
        return os.path.join(dot_git, "logs")
    if os.path.isfile(dot_git):
        try:
            git_dir = git(path, "rev-parse", "--git-dir").strip()
        except (OSError, subprocess.SubprocessError):
            return None
        resolved = git_dir if os.path.isabs(git_dir) else os.path.normpath(os.path.join(path, git_dir))
        return os.path.join(resolved, "logs")
    return None


def within(path, parent):
    return path == parent or path.startswith(parent + os.sep)


def check_unused(path, now, busy, live):
    if now - newest_change(path) < QUIET_DAYS * DAY:
        raise Keep("changed in the last {} days".format(QUIET_DAYS))
    if any(within(used, str(path)) for used in list(busy()) + live):
        raise Keep("in use by a process or terminal")


def check_clean(path):
    # First: `git status` runs a filter that the checkout's own config defines.
    names = git(path, "config", "--local", "--name-only", "--list").splitlines()
    if any(name.startswith(("filter.", "include.", "includeif.")) for name in names):
        raise Keep("its Git config defines a filter or include")
    if any(line[0] != "H" for line in git(path, "ls-files", "-v").splitlines()):
        raise Keep("a file's edits may be hidden from git status")
    for line in git(path, "status", "--porcelain", "--ignored", "--untracked-files=all").splitlines():
        if not line.startswith("!! "):
            raise Keep("uncommitted or untracked work")
        parts = line[3:].strip('"').rstrip("/").split("/")
        if not any(part in REGENERABLE or part.endswith((".egg-info", ".tsbuildinfo")) for part in parts):
            raise Keep("ignored file that may not be regenerable: " + line[3:])
    if (path / ".gitmodules").exists():
        raise Keep("has submodules, which are not checked")


class GitHub:
    """The commits on each repository's GitHub branches and pull requests, fetched once per run."""

    def __init__(self, directory, remote):
        self.directory, self.remote, self.known = Path(directory), remote, {}

    def commits(self, slug):
        if slug not in self.known:
            copy = Path(tempfile.mkdtemp(dir=str(self.directory)))
            git(copy, "init", "-q", "--bare")
            git(copy, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
                "fetch", "-q", "--no-tags", self.remote(slug),
                "+refs/heads/*:refs/remotes/branch/*", "+refs/pull/*/head:refs/remotes/pull/*")
            self.known[slug] = set(git(copy, "rev-list", "--all").split())
        return self.known[slug]


def check_published(path, slug, github):
    """Every commit stored in the checkout is on GitHub, also one that only the reflog or a fetch left behind."""
    if git(path, "for-each-ref", "refs/stash").strip():
        raise Keep("has a stash")
    stored = git(path, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)")
    held = {line.split()[1] for line in stored.splitlines() if line.startswith("commit ")}
    missing = sorted(held - github.commits(slug))
    if missing:
        raise Keep("{} commits not on GitHub, such as {}".format(len(missing), missing[0][:12]))


def check_workspace_published(path, slug, branch_name, github):
    """For a linked worktree (shared object store), verify HEAD is on GitHub and no stash belongs to it."""
    head = git(path, "rev-parse", "HEAD").strip()
    if head not in github.commits(slug):
        raise Keep("HEAD {} is not on GitHub".format(head[:12]))
    stashes = git(path, "stash", "list", "--format=%P\t%s").splitlines()
    for line in stashes:
        parents, _, subject = line.partition("\t")
        if head in parents.split() or (branch_name and "on " + branch_name + ":" in subject):
            raise Keep("has a stash")
    return head


def workspace_slug(path):
    """GitHub owner/repo slug from a workspace's origin remote."""
    try:
        url = git(path, "remote", "get-url", "origin").strip()
    except subprocess.CalledProcessError as exc:
        raise Keep("no origin remote") from exc
    match = SLUG.search(url)
    if not match:
        raise Keep("origin is not a GitHub repository")
    return match.group(1)


def workspace_prs(run, slug, branch_name, cache):
    """Fetch PRs for (slug, branch_name) once per run via `gh pr list`."""
    key = (slug, branch_name)
    if key not in cache:
        raw = run(["gh", "pr", "list", "--repo", slug, "--head", branch_name,
                   "--state", "all", "--json", "number,state,headRefOid", "--limit", "20"])
        cache[key] = json.loads(raw)
    return cache[key]


def check_workspace(row, now, busy, live, github, run, pr_cache, skip_repos):
    """Return (reason, delete_branch) if a non-root branch workspace is safe to remove, else raise Keep."""
    path = Path(row["path"])
    repo_name = row.get("repo") or ""
    if repo_name in skip_repos:
        raise Keep("repo opted out")
    if not (path / ".git").is_file():
        raise Keep("not a linked worktree")
    if any(within(used, str(path)) for used in list(busy()) + live):
        raise Keep("in use by a process or terminal")
    check_clean(path)
    slug = workspace_slug(path)
    branch_ref = row.get("branch") or ""
    branch_name = branch_ref[len("refs/heads/"):] if branch_ref.startswith("refs/heads/") else ""
    head = check_workspace_published(path, slug, branch_name, github)
    age = now - newest_change(path)
    if branch_name:
        prs = workspace_prs(run, slug, branch_name, pr_cache)
        if any(pr.get("state") == "OPEN" for pr in prs):
            raise Keep("has an open PR")
        matched = [pr for pr in prs if pr.get("state") in FINISHED_PR and pr.get("headRefOid") == head]
        if matched:
            if age < WORKSPACE_FINISHED_DAYS * DAY:
                raise Keep("finished PR, changed in the last {} day(s)".format(WORKSPACE_FINISHED_DAYS))
            pr = matched[0]
            return "finished (PR #{} {})".format(pr["number"], pr["state"].lower()), True
    if age < IDLE_DAYS * DAY:
        raise Keep("changed in the last {} days".format(IDLE_DAYS))
    return "stale (no open PR, untouched {}+ days)".format(IDLE_DAYS), False


def borrowed(paths):
    """Object directories that some repository borrows from another."""
    found = []
    for path in paths:
        alternates = Path(path) / ".git/objects/info/alternates"
        if alternates.is_file():
            found.extend(os.path.realpath(alternates.parent.parent / line) for line in alternates.read_text().splitlines() if line)
    return found


def hide(run, project_ids):
    """Take removed checkouts out of Orca's sidebar; Orca has no command that forgets a project."""
    try:
        for project_id in project_ids:
            result_of(run, [orca(), "repo", "hide", "--repo", "id:" + project_id, "--json"])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False
    return True


def sweep(run, args, now, remote, busy, outcome, save):
    records = read_records(run, args.registry)
    listing = result_of(run, [orca(), "worktree", "ps", "--limit", "1000", "--json"])
    if listing["truncated"]:
        raise RuntimeError("Orca cut its workspace list short, so live terminals cannot be ruled out")
    live = [row["path"] for row in listing["worktrees"]
            if row["liveTerminalCount"] or row["unverifiableTerminalCount"] or row["agents"]]
    projects = result_of(run, [orca(), "repo", "list", "--json"])["repos"]
    known = {row["path"] for row in listing["worktrees"]} | {project["path"] for project in projects}
    root = Path(args.root).resolve()
    checkouts = sorted(path for path in root.iterdir() if path.is_dir() and not path.is_symlink())

    def check_once(path, github):
        if not (path / ".git").is_dir():
            raise Keep("not a full clone")
        check_unused(path, now, busy, live)
        if any(within(used, str(path)) for used in borrowed(known.union(map(str, checkouts)))):
            raise Keep("another checkout borrows its objects")
        worktrees = path / ".git/worktrees"
        if worktrees.is_dir() and any(worktrees.iterdir()):
            raise Keep("has a linked worktree elsewhere")
        slug = repository_of(path, records)
        check_clean(path)
        check_published(path, slug, github)

    def check(path, github):
        check_once(path, github)
        # Every check again: the first GitHub fetch can take minutes. The second pass reuses it, so it is quick.
        check_once(path, github)

    with tempfile.TemporaryDirectory() as directory:
        github = GitHub(directory, remote)
        for path in checkouts:
            name = str(path)
            try:
                check(path, github)
            except Keep as reason:
                outcome["kept"][name] = str(reason)
                continue
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                outcome["kept"][name] = "could not check: " + type(error).__name__
                continue
            if not args.delete:
                outcome["removable"].append(name)
                continue
            try:
                shutil.rmtree(path)
            except OSError as error:
                outcome["kept"][name] = "removal failed partway: " + type(error).__name__
                continue
            outcome["removed"].append(name)
            if not hide(run, [project["id"] for project in projects if project["path"] == name]):
                outcome["not_hidden"].append(name)
            save()

        pr_cache = {}
        skip_repos = set(args.skip_repo)
        branch_workspaces = sorted(
            (row for row in listing["worktrees"]
             if row.get("workspaceKind") == "git"
             and row.get("isMainWorktree") is False
             and not within(row["path"], str(root))),
            key=lambda row: row["path"],
        )
        handled_workspaces = set()
        for row in branch_workspaces:
            name = row["path"]
            handled_workspaces.add(name)
            try:
                check_workspace(row, now, busy, live, github, run, pr_cache, skip_repos)
                # Second pass after GitHub/PR fetch to guard against concurrent edits or sessions.
                reason, delete_branch = check_workspace(row, now, busy, live, github, run, pr_cache, skip_repos)
            except Keep as why:
                outcome["workspaces"]["kept"][name] = str(why)
                continue
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                outcome["workspaces"]["kept"][name] = "could not check: " + type(error).__name__
                continue
            if not args.delete_workspaces:
                outcome["workspaces"]["removable"][name] = reason
                continue
            cmd = [orca(), "worktree", "rm", "--worktree", "path:" + name]
            if delete_branch:
                cmd.append("--delete-branch")
            cmd.append("--json")
            try:
                result_of(run, cmd)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                outcome["workspaces"]["kept"][name] = "removal failed: " + type(error).__name__
                continue
            outcome["workspaces"]["removed"].append(name)
            save()
    outcome["idle"] = idle_workspaces(known - handled_workspaces, root, now)


def idle_workspaces(paths, root, now):
    idle = []
    for path in sorted(paths):
        if within(path, str(root)) or not os.path.isdir(path):
            continue
        try:
            if now - newest_change(path) >= IDLE_DAYS * DAY:
                idle.append(path)
        except OSError:
            pass  # unreadable: not listed, and nothing is ever done to a workspace anyway
    return idle


def main(argv=None, run=None, now=None, remote=None, busy=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--delete", action="store_true", help="remove task checkouts that pass every check")
    parser.add_argument("--delete-workspaces", action="store_true",
                        help="remove non-root branch workspaces that pass every check")
    parser.add_argument("--skip-repo", action="append", default=[],
                        help="repository name to opt out of workspace auto-cleanup (repeatable)")
    parser.add_argument("--root", default=str(CHECKOUTS))
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE))
    parser.add_argument("--registry", default=str(ROOT / "config/registry.json"))
    args = parser.parse_args(argv)
    now = time.time() if now is None else now
    outcome = {"ran_at": now, "delete": args.delete, "delete_workspaces": args.delete_workspaces,
               "error": "the run did not finish",
               "disk_free_gb": shutil.disk_usage(args.root).free // 2 ** 30,
               "removable": [], "removed": [], "not_hidden": [], "kept": {}, "idle": [],
               "workspaces": {"removable": {}, "removed": [], "kept": {}}}
    state = Path(args.state_dir)
    state.mkdir(parents=True, exist_ok=True)

    def save():
        temporary = state / (RESULT + ".tmp")
        temporary.write_text(json.dumps(outcome, indent=1) + "\n")
        temporary.replace(state / RESULT)

    save()
    try:
        if remote is None:
            sign_in()
        sweep(run or run_command, args, now, remote or github_url, busy or process_directories, outcome, save)
        outcome["error"] = None
    except Exception as error:  # noqa: BLE001 - the failure must reach the result file for Sweepie to report
        outcome["error"] = repr(error)
    save()
    print(json.dumps({key: len(value) if isinstance(value, (list, dict)) else value
                      for key, value in outcome.items()}))
    return 1 if outcome["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
