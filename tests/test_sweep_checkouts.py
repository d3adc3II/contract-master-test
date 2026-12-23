"""scripts/sweep_checkouts.py: remove finished task checkouts, keep everything else (docs/plans/sweepie.md)."""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from contract_master.contracts import ROOT

SPEC = importlib.util.spec_from_file_location("sweep_checkouts", ROOT / "scripts/sweep_checkouts.py")
sweep = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sweep)

DAY = 86400
REPO = "d3hl/sample"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()


class SweepTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "tasks"
        self.root.mkdir()
        self.state = self.base / "state"
        self.github = self.base / "github.git"
        git(self.base, "init", "-q", "--bare", "-b", "main", str(self.github))
        seed = self.clone(self.base / "seed")
        (seed / "a.txt").write_text("a\n")
        (seed / ".gitignore").write_text("__pycache__/\n.state/\n")
        git(seed, "add", ".")
        git(seed, "commit", "-qm", "one")
        git(seed, "push", "-q", "origin", "HEAD:main")
        self.registry = self.base / "registry.json"
        self.registry.write_text(json.dumps({"repositories": {"sample": {"url": "https://github.com/" + REPO}}}))
        self.records, self.reviews, self.rows, self.projects, self.hidden = {}, [], [], [], []
        self.prs, self.removed_worktrees = {}, []
        self.remote = lambda slug: str(self.github)
        self.busy = set()
        self.listing = {"truncated": False}
        self.now = time.time() + 30 * DAY

    def clone(self, path):
        git(self.base, "clone", "-q", str(self.github), str(path))
        return path

    def commit(self, path, name="b.txt"):
        (path / name).write_text(name)
        git(path, "add", name)
        git(path, "commit", "-qm", name)
        return git(path, "rev-parse", "HEAD")

    def checkout(self, name="task-1", phase="done", record=True, **fields):
        path = self.clone(self.root / name)
        if record:
            self.records[name] = {"id": name, "phase": phase, "workspace": str(path),
                                  "issue": {"repo_id": "sample"}, **fields}
        return path

    @staticmethod
    def row(path, live=0, **extra):
        return {"path": str(path), "liveTerminalCount": live, "unverifiableTerminalCount": 0, "agents": [], **extra}

    def branch_workspace(self, name="feat-1", branch="feat/one", repo="sample", live=0, push=True):
        main = self.base / ("main-" + repo)
        if not main.exists():
            self.clone(main)
        wt = self.base / "worktrees" / name
        wt.parent.mkdir(parents=True, exist_ok=True)
        git(main, "worktree", "add", "-q", "-b", branch, str(wt))
        head = self.commit(wt, name + ".txt")
        if push:
            git(wt, "push", "-q", str(self.github), "HEAD:refs/heads/" + branch)
        git(main, "remote", "set-url", "origin", "https://github.com/" + REPO + ".git")
        self.rows.append(self.row(wt, live=live, workspaceKind="git", isMainWorktree=False,
                                  repo=repo, branch="refs/heads/" + branch))
        return wt, head

    def run_command(self, argv):
        joined = " ".join(argv)
        if joined.endswith(" tasks"):
            result = [{"id": key} for key in self.records]
        elif "show" in argv:
            result = self.records[argv[-1]]
        elif joined.endswith(" review-list"):
            result = self.reviews
        elif "worktree ps" in joined:
            result = {"worktrees": self.rows, **self.listing}
        elif "worktree rm" in joined:
            self.removed_worktrees.append(argv)
            result = {}
        elif "repo list" in joined:
            result = {"repos": self.projects}
        elif "repo hide" in joined:
            self.hidden.append(argv[argv.index("--repo") + 1])
            result = {}
        elif argv[:3] == ["gh", "pr", "list"]:
            repo = argv[argv.index("--repo") + 1]
            head = argv[argv.index("--head") + 1]
            return json.dumps(self.prs.get((repo, head), []))
        else:
            raise AssertionError("unexpected command: " + joined)
        return json.dumps({"ok": True, "result": result})

    def sweep(self, *extra, run=None, busy=None):
        argv = ["--root", str(self.root), "--state-dir", str(self.state), "--registry", str(self.registry), *extra]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.code = sweep.main(argv, run=run or self.run_command, now=self.now,
                                   remote=self.remote, busy=busy or (lambda: set(self.busy)))
        return json.loads((self.state / "sweep-result.json").read_text())

    def assert_kept(self, path, reason):
        result = self.sweep("--delete")
        self.assertIn(reason, result["kept"][str(path)])
        self.assertTrue(path.exists())
        self.assertEqual(result["removed"], [])

    def test_finished_checkout_is_only_reported_without_delete(self):
        path = self.checkout()
        result = self.sweep()
        self.assertEqual(result["removable"], [str(path)])
        self.assertEqual(result["removed"], [])
        self.assertTrue(path.exists())

    def test_delete_removes_it_and_hides_its_orca_project(self):
        path = self.checkout()
        self.projects.append({"id": "p1", "path": str(path)})
        result = self.sweep("--delete")
        self.assertEqual(result["removed"], [str(path)])
        self.assertFalse(path.exists())
        self.assertEqual(self.hidden, ["id:p1"])

    def test_unfinished_and_unrecorded_checkouts_are_kept(self):
        escalated = self.checkout("task-1", "escalated")
        unknown = self.checkout("task-2", record=False)
        result = self.sweep("--delete")
        self.assertIn("not finished", result["kept"][str(escalated)])
        self.assertIn("no record", result["kept"][str(unknown)])
        self.assertEqual(result["removed"], [])

    def test_a_clone_at_a_finished_commit_is_removed_unless_open_work_names_it(self):
        task = self.checkout()
        head = self.commit(task)
        git(task, "push", "-q", "origin", "HEAD:refs/heads/task/1")
        self.records["task-1"]["output_commit"] = head
        verify = self.clone(self.root / "verify-1")
        git(verify, "checkout", "-q", head)
        self.assertIn(str(verify), self.sweep()["removable"])
        self.reviews.append({"phase": "awaiting_merge", "repo": REPO, "head_sha": head})
        self.assertIn("no record", self.sweep()["kept"][str(verify)])

    def test_a_closed_governance_record_finishes_its_clone(self):
        path = self.checkout("governance-pr1", record=False)
        self.reviews.append({"phase": "closed", "repo": REPO, "head_sha": git(path, "rev-parse", "HEAD")})
        self.assertEqual(self.sweep()["removable"], [str(path)])

    def test_work_that_github_lacks_is_kept(self):
        path = self.checkout()
        self.commit(path)
        self.assert_kept(path, "not on GitHub")

    def test_a_commit_on_another_local_branch_is_kept(self):
        path = self.checkout()
        git(path, "checkout", "-q", "-b", "attempt1")
        self.commit(path)
        git(path, "checkout", "-q", "main")
        self.assert_kept(path, "not on GitHub")

    def test_a_commit_on_a_pull_request_only_counts_as_on_github(self):
        path = self.checkout()
        self.commit(path)
        git(path, "push", "-q", "origin", "HEAD:refs/pull/1/head")
        self.assertEqual(self.sweep()["removable"], [str(path)])

    def test_uncommitted_untracked_stashed_and_unknown_ignored_work_is_kept(self):
        def edit(path):
            (path / "a.txt").write_text("changed\n")

        def untracked(path):
            (path / "new.txt").write_text("new\n")

        def stash(path):
            edit(path)
            git(path, "stash")

        def database(path):
            (path / ".state").mkdir()
            (path / ".state/manager.sqlite3").write_text("data")

        cases = [(edit, "uncommitted"), (untracked, "uncommitted"), (stash, "stash"), (database, "ignored")]
        for number, (change, reason) in enumerate(cases):
            with self.subTest(change=change.__name__):
                path = self.checkout("task-{}".format(number))
                change(path)
                self.assertIn(reason, self.sweep("--delete")["kept"][str(path)])
                self.assertTrue(path.exists())

    def test_regenerable_ignored_files_do_not_keep_a_checkout(self):
        path = self.checkout()
        (path / "__pycache__").mkdir()
        (path / "__pycache__/x.pyc").write_text("x")
        self.assertEqual(self.sweep()["removable"], [str(path)])

    def test_a_recently_changed_checkout_is_kept(self):
        path = self.checkout()
        os.utime(path / "a.txt", (self.now - 6 * DAY,) * 2)
        self.assert_kept(path, "changed in the last 7 days")

    def test_reading_a_checkout_does_not_restart_its_seven_days_but_a_commit_does(self):
        path = self.checkout()
        recent = (self.now - DAY,) * 2
        os.utime(path / ".git/index", recent)
        os.utime(path / ".git", recent)
        self.assertEqual(self.sweep()["removable"], [str(path)])
        os.utime(path / ".git/logs/HEAD", recent)
        self.assert_kept(path, "changed in the last 7 days")

    def test_a_checkout_in_use_is_kept(self):
        process = self.checkout("task-1")
        terminal = self.checkout("task-2")
        self.busy.add(str(process / "sub"))
        self.rows.append(self.row(terminal, live=1))
        result = self.sweep("--delete")
        self.assertIn("in use", result["kept"][str(process)])
        self.assertIn("in use", result["kept"][str(terminal)])

    def test_an_orca_answer_without_the_expected_fields_stops_the_run(self):
        path = self.checkout()
        self.rows.append({"path": str(path)})
        self.assertIn("KeyError", self.sweep("--delete")["error"])
        self.rows.clear()
        for self.listing in ({}, {"truncated": True}):
            self.assertIsNotNone(self.sweep("--delete")["error"])
        self.assertTrue(path.exists())

    def test_a_commit_that_no_branch_names_is_kept(self):
        path = self.checkout()
        git(path, "checkout", "-q", "--detach")
        self.commit(path)
        git(path, "checkout", "-q", "main")
        self.assert_kept(path, "not on GitHub")

    def test_a_commit_fetched_from_another_checkout_is_kept(self):
        path, other = self.checkout(), self.clone(self.base / "other")
        head = self.commit(other)
        git(path, "fetch", "-q", str(other), head)
        self.assert_kept(path, "not on GitHub")

    def test_edits_hidden_from_git_status_are_kept(self):
        for number, flag in enumerate(("--skip-worktree", "--assume-unchanged")):
            with self.subTest(flag=flag):
                path = self.checkout("task-{}".format(number))
                git(path, "update-index", flag, "a.txt")
                (path / "a.txt").write_text("changed\n")
                self.assertIn("hidden", self.sweep("--delete")["kept"][str(path)])

    def test_a_checkout_with_its_own_filter_is_kept_without_running_it(self):
        path = self.checkout()
        ran = self.base / "ran"
        git(path, "config", "filter.x.clean", "touch {}; cat".format(ran))
        (path / ".git/info/attributes").write_text("* filter=x\n")
        os.utime(path / "a.txt", (1, 1))
        self.assert_kept(path, "filter")
        self.assertFalse(ran.exists())

    def test_work_saved_during_the_github_check_is_kept(self):
        path = self.checkout()

        def edit_meanwhile(slug):
            (path / "new.txt").write_text("new\n")
            return str(self.github)

        self.remote = edit_meanwhile
        self.assert_kept(path, "uncommitted")

    def test_a_commit_fetched_during_the_github_check_is_kept(self):
        path, other = self.checkout(), self.clone(self.base / "other")
        head = self.commit(other)

        def fetch_meanwhile(slug):
            git(path, "fetch", "-q", str(other), head)
            return str(self.github)

        self.remote = fetch_meanwhile
        self.assert_kept(path, "not on GitHub")

    def test_a_linked_worktree_added_during_the_github_check_is_kept(self):
        path = self.checkout()

        def add_meanwhile(slug):
            git(path, "worktree", "add", "-q", "--detach", str(self.base / "elsewhere"))
            return str(self.github)

        self.remote = add_meanwhile
        self.assert_kept(path, "linked worktree")

    def test_an_interrupted_run_leaves_a_result_that_says_so(self):
        first, second = self.checkout("task-1"), self.checkout("task-2")

        def killed():
            if not first.exists():
                raise KeyboardInterrupt
            return set()

        with self.assertRaises(KeyboardInterrupt):
            self.sweep("--delete", busy=killed)
        result = json.loads((self.state / "sweep-result.json").read_text())
        self.assertEqual(result["removed"], [str(first)])
        self.assertIn("did not finish", result["error"])
        self.assertTrue(second.exists())

    def test_free_disk_space_is_reported(self):
        self.assertIsInstance(self.sweep()["disk_free_gb"], int)

    def test_a_checkout_whose_objects_another_borrows_is_kept(self):
        path = self.checkout()
        borrower = self.root / "borrower"
        git(self.base, "clone", "-q", "--shared", str(path), str(borrower))
        self.assert_kept(path, "borrows")

    def test_a_borrower_that_is_an_orca_workspace_counts_too(self):
        path = self.checkout()
        borrower = self.base / "workspace"
        git(self.base, "clone", "-q", "--shared", str(path), str(borrower))
        self.rows.append(self.row(borrower))
        self.assert_kept(path, "borrows")

    def test_a_checkout_with_linked_worktrees_is_kept(self):
        path = self.checkout()
        git(path, "worktree", "add", "-q", "--detach", str(self.base / "elsewhere"))
        self.assert_kept(path, "linked worktree")

    def test_a_project_that_cannot_be_hidden_is_reported_beside_the_removal(self):
        path = self.checkout()
        self.projects.append({"id": "p1", "path": str(path)})

        def no_hide(argv):
            if "hide" in argv:
                raise subprocess.CalledProcessError(1, argv)
            return self.run_command(argv)

        result = self.sweep("--delete", run=no_hide)
        self.assertEqual((result["removed"], result["not_hidden"], result["kept"]), ([str(path)], [str(path)], {}))

    def test_a_linked_worktree_is_kept(self):
        main = self.checkout("task-1", "escalated")
        linked = self.root / "task-2"
        git(main, "worktree", "add", "-q", "--detach", str(linked))
        self.records["task-2"] = {"phase": "done", "workspace": str(linked), "issue": {"repo_id": "sample"}}
        self.assert_kept(linked, "not a full clone")

    def test_github_being_unreachable_keeps_the_checkout(self):
        path = self.checkout()
        self.github.rename(self.base / "gone.git")
        self.assert_kept(path, "could not check")

    def test_idle_workspaces_are_listed_and_never_removed(self):
        workspace = self.clone(self.base / "workspace")
        self.projects.append({"id": "w", "path": str(workspace)})
        self.assertEqual(self.sweep("--delete")["idle"], [str(workspace)])
        self.assertTrue(workspace.exists())
        os.utime(workspace / "a.txt", (self.now - DAY,) * 2)
        self.assertEqual(self.sweep()["idle"], [])

    def test_a_fetch_does_not_make_a_workspace_active(self):
        workspace = self.clone(self.base / "workspace")
        self.projects.append({"id": "w", "path": str(workspace)})
        log = workspace / ".git/logs/refs/remotes/origin/HEAD"
        self.assertTrue(log.exists())
        os.utime(log, (self.now - DAY,) * 2)
        self.assertEqual(self.sweep()["idle"], [str(workspace)])

    def test_sign_in_uses_the_first_bus_with_a_working_github_login(self):
        def gh(argv, env, **_):
            return subprocess.CompletedProcess(argv, 0 if env["DBUS_SESSION_BUS_ADDRESS"].endswith("good") else 1)

        with unittest.mock.patch.dict(os.environ):
            sweep.sign_in(gh, ["/bad", "/good"])
            self.assertEqual(os.environ["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/good")
            with self.assertRaisesRegex(RuntimeError, "GitHub login"):
                sweep.sign_in(gh, ["/bad"])

    def test_a_failed_run_removes_nothing_and_records_why(self):
        path = self.checkout()

        def broken(argv):
            raise subprocess.CalledProcessError(1, argv)

        result = self.sweep("--delete", run=broken)
        self.assertEqual(self.code, 1)
        self.assertIn("CalledProcessError", result["error"])
        self.assertTrue(path.exists())

    def test_finished_workspace_is_reported_without_delete_workspaces_and_removed_with_it(self):
        wt, head = self.branch_workspace()
        (wt / "__pycache__").mkdir()
        (wt / "__pycache__/x.pyc").write_text("x")
        self.prs[(REPO, "feat/one")] = [{"number": 42, "state": "MERGED", "headRefOid": head}]
        # --delete alone only deletes task checkouts, not workspaces
        report = self.sweep("--delete")
        self.assertIn("PR #42 merged", report["workspaces"]["removable"][str(wt)])
        self.assertEqual(report["workspaces"]["removed"], [])
        self.assertEqual(self.removed_worktrees, [])
        # --delete-workspaces removes it via orca worktree rm --delete-branch
        deleted = self.sweep("--delete-workspaces")
        self.assertEqual(deleted["workspaces"]["removed"], [str(wt)])
        self.assertEqual(len(self.removed_worktrees), 1)
        self.assertIn("--delete-branch", self.removed_worktrees[0])
        self.assertIn("path:" + str(wt), self.removed_worktrees[0])

    def test_finished_workspace_touched_within_one_day_or_with_newer_commits_is_kept(self):
        wt, head = self.branch_workspace("recent", "feat/recent")
        self.prs[(REPO, "feat/recent")] = [{"number": 43, "state": "MERGED", "headRefOid": head}]
        os.utime(wt / "recent.txt", (self.now - 12 * 3600,) * 2)
        result = self.sweep("--delete-workspaces")
        self.assertIn("last 1 day", result["workspaces"]["kept"][str(wt)])
        # New commit after merge (within 14d) does not match merged headRefOid
        wt2, _ = self.branch_workspace("newer", "feat/newer")
        self.prs[(REPO, "feat/newer")] = [{"number": 44, "state": "MERGED", "headRefOid": "0" * 40}]
        os.utime(wt2 / "newer.txt", (self.now - 5 * DAY,) * 2)
        result = self.sweep("--delete-workspaces")
        self.assertIn("last 14 days", result["workspaces"]["kept"][str(wt2)])

    def test_stale_workspace_without_open_pr_is_removed_without_delete_branch(self):
        wt, _ = self.branch_workspace("stale", "feat/stale")
        result = self.sweep("--delete-workspaces")
        self.assertEqual(result["workspaces"]["removed"], [str(wt)])
        self.assertNotIn("--delete-branch", self.removed_worktrees[0])

    def test_workspace_with_open_pr_is_kept(self):
        wt, head = self.branch_workspace("open-pr", "feat/open")
        self.prs[(REPO, "feat/open")] = [{"number": 45, "state": "OPEN", "headRefOid": head}]
        result = self.sweep("--delete-workspaces")
        self.assertIn("open PR", result["workspaces"]["kept"][str(wt)])
        self.assertEqual(self.removed_worktrees, [])

    def test_dirty_unpushed_ignored_in_use_stashed_and_opted_out_workspaces_are_kept(self):
        wt_dirty, _ = self.branch_workspace("dirty", "feat/dirty")
        (wt_dirty / "dirty.txt").write_text("edited\n")
        wt_unpushed, _ = self.branch_workspace("unpushed", "feat/unpushed", push=False)
        wt_ignored, _ = self.branch_workspace("ignored", "feat/ignored")
        (wt_ignored / ".state").mkdir()
        (wt_ignored / ".state/db.sqlite3").write_text("data")
        wt_busy, _ = self.branch_workspace("busy", "feat/busy", live=1)
        wt_stash, _ = self.branch_workspace("stashed", "feat/stashed")
        (wt_stash / "stashed.txt").write_text("edited\n")
        git(wt_stash, "stash")
        wt_skip, _ = self.branch_workspace("skip", "feat/skip", repo="opted-out")
        result = self.sweep("--delete-workspaces", "--skip-repo", "opted-out")
        kept = result["workspaces"]["kept"]
        self.assertIn("uncommitted", kept[str(wt_dirty)])
        self.assertIn("not on GitHub", kept[str(wt_unpushed)])
        self.assertIn("ignored", kept[str(wt_ignored)])
        self.assertIn("in use", kept[str(wt_busy)])
        self.assertIn("stash", kept[str(wt_stash)])
        self.assertIn("opted out", kept[str(wt_skip)])
        self.assertEqual(self.removed_worktrees, [])

    def test_folder_and_main_workspaces_are_never_auto_deleted(self):
        folder = self.base / "folder-ws"
        folder.mkdir()
        main = self.clone(self.base / "main-ws")
        self.rows.append(self.row(folder, workspaceKind="folder-workspace", isMainWorktree=False, repo="Bots"))
        self.rows.append(self.row(main, workspaceKind="git", isMainWorktree=True, repo="sample"))
        result = self.sweep("--delete-workspaces")
        self.assertEqual(result["workspaces"], {"removable": {}, "removed": [], "kept": {}})
        self.assertEqual(self.removed_worktrees, [])
        self.assertIn(str(folder), result["idle"])
        self.assertIn(str(main), result["idle"])

    def test_workspace_edited_during_github_check_is_kept(self):
        wt, _ = self.branch_workspace("race", "feat/race")

        def edit_meanwhile(slug):
            (wt / "new.txt").write_text("race\n")
            return str(self.github)

        self.remote = edit_meanwhile
        result = self.sweep("--delete-workspaces")
        self.assertIn("uncommitted", result["workspaces"]["kept"][str(wt)])
        self.assertEqual(self.removed_worktrees, [])


if __name__ == "__main__":
    unittest.main()
