import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from contract_master import guard
from contract_master.contracts import ROOT
from contract_master.store import Store
from contract_master.turns import TurnLease


LINEAR_SERVERS = ("mcp__linear__", "mcp__claude_ai_Linear__")
# The tool names both Linear MCP servers exposed on 2026-12-20 (D3S-280).
LINEAR_READS = """
AggregateInitiatives AggregateProjects CheckTriageResponsibility DescribeEntityTypes ExtractImages
GetCurrentUser GetProjectUpdateDraft GetPullRequestCheckLogs GetPullRequestDiff GetPullRequestFile
GetRiskAssessment ListAutomationRepositories ListAutomations ListCycles ListDocumentTemplates
ListDocuments ListEligibleTeamsForSkillSharing ListInboxNotifications ListInitiativeLabels
ListInitiativeUpdates ListInitiativeViews ListInitiativesInView ListIssueLabels ListIssueTemplates
ListIssueViews ListIssues ListProjectLabels ListProjectTemplates ListProjectUpdates ListProjectViews
ListProjects ListPullRequests ListReleaseNotes ListReleasePipelines ListReleases ListReviewCriteria
ListTeamMembers ListTeamResources ListTeams ListUserSkills ListUsers ListWorkspaceResources
QueryInitiativeActivity QueryIssueActivity QueryProjectActivity ReadFile ReadSkillGuide
RetrieveEntities SearchDocumentation SearchEntities ViewImage
""".split()
# One or more per write verb; a verb the guard does not know as a read is refused.
LINEAR_WRITES = """
AddTeamMember BulkAddTeamMember BulkUpdateIssue CreateAttachmentFromUpload CreateIssue CreateProject
DeleteComment DeleteIssue EditComment EnablePullRequestAutoMerge GenerateReleaseNoteContent
MergeIssueLabels MergePullRequest PinDocument PostComment PrepareFileUpload RemoveTeamMember
ReportMissingFeature RerunPullRequestReview ResolveComment RestoreIssue RetireIssueLabel
RetryPullRequestCheck RunAutomation SaveReviewCriterion SetReminder ShareDocument
SubmitPullRequestReview SuggestIssueProperties UpdateIssue UpdateProject UpsertProjectUpdateDraft
""".split()


def bash(command):
    return {"tool_name": "Bash", "tool_input": {"command": command}}


def write(path, cwd="/"):
    return {"tool_name": "Write", "tool_input": {"file_path": path, "content": "x"}, "cwd": cwd}


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        registry = {"repositories": {"a/b": {"runner_config": "config/deepseek.json"},
                                     "c/d": {"runner_config": "config/off.json"}}}
        (self.root / "config/registry.json").write_text(json.dumps(registry))
        (self.root / "config/deepseek.json").write_text(json.dumps(
            {"role": "deepseek", "enabled": True, "environment": "rh1-d3", "agent": "opencode2"}))
        (self.root / "config/off.json").write_text(json.dumps(
            {"role": "deepseek", "enabled": False, "environment": "old", "agent": "opencode1"}))

    def tearDown(self):
        self.tmp.cleanup()

    def blocked(self, event):
        return guard.check(event, self.root)

    def test_edits_outside_temp_are_blocked(self):
        self.assertIn("DeepSeek", self.blocked(write(str(ROOT / "contract_master/manager.py"))))
        self.assertIsNotNone(self.blocked(write("src/app.py", cwd=str(ROOT))))
        self.assertIsNotNone(self.blocked({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "/srv/n.ipynb"}}))
        self.assertIsNotNone(self.blocked({"tool_name": "Edit", "tool_input": {}}))
        self.assertIsNotNone(self.blocked(write(tempfile.gettempdir() + "/../etc/passwd")))

    def test_spec_files_in_temp_are_allowed(self):
        self.assertIsNone(self.blocked(write(tempfile.gettempdir() + "/claude-1/spec.md")))
        self.assertIsNone(self.blocked(write("spec.md", cwd=tempfile.gettempdir())))
        notebook = {"notebook_path": tempfile.gettempdir() + "/n.ipynb"}
        self.assertIsNone(self.blocked({"tool_name": "NotebookEdit", "tool_input": notebook}))

    def test_commit_push_and_merge_are_blocked(self):
        for command in ("git commit -m x", "git -C /repo push origin main", "cd x && git commit -F m.txt",
                        "GIT_AUTHOR_NAME=a git commit", "/usr/bin/gh pr merge 5 --squash",
                        "git -c a=b --no-pager commit -m x", "git --work-tree /w push",
                        "git --git-dir /r/.git push", "git push > /dev/null 2>&1"):
            self.assertIsNotNone(self.blocked(bash(command)), command)
        for command in ("git status", "git log --grep commit", "gh pr view 5", "echo git commit", "echo pr merge",
                        "git", "git -C", "git -C commit status", "git --version",
                        "python3 -m contract_master codex-merge T tok"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_gh_options_do_not_hide_a_merge(self):
        for command in ("gh -R a/b pr merge 5", "gh pr -R a/b merge 5", "gh --repo a/b pr merge 5 --squash",
                        "gh --repo=a/b pr merge 5", "gh pr --repo a/b merge", "GH_HOST=x gh -R a/b pr -R a/b merge 5"):
            self.assertIn("only the Codex App merges", self.blocked(bash(command)) or "", command)
        for command in ("gh -R a/b pr view 5", "gh pr -R a/b checks 5", "gh -R merge pr view 5", "gh pr", "gh -R",
                        "gh pr list --search merge", "gh pr view merge"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_a_shell_block_does_not_hide_a_command(self):
        for command in ("if true; then git push; fi", "if git push; then echo x; fi",
                        "while ! git push; do sleep 1; done",
                        "for i in 1 2; do git push; done", "for i in 1 2\ndo\n  git push\ndone",
                        "if a; then b; elif git push; then c; else d; fi", "if a; then b; else git push; fi",
                        "until git push; do sleep 1; done", "{ git push; }", "! git push", "time -p git push",
                        "(cd x);git push", "(cd x)&&git push", "(cd x) && (git push)", "f() { git push; }",
                        "case x in a) git push;; esac", "case x in a) b;; c) git push;; esac",
                        "bash -c 'git push'", "sh -ec 'cd x && git push'", "/bin/bash -o pipefail -lc 'git push' name",
                        "bash -c 'if a; then git push; fi'", "timeout 60 bash -c \"sh -c 'git push'\"",
                        "zsh -c -e 'git push'", "for x in 1; do A=1 timeout 5 git push; done"):
            self.assertIn("Blocked git push", self.blocked(bash(command)) or "", command)
        self.assertIn("cannot parse", self.blocked(bash("bash -c \"git push 'x\"")))
        self.assertIn("raw verifier", self.blocked(bash("for i in 1; do agy models; done")))
        for command in ("if git status; then echo git push; fi", "for f in git push; do echo $f; done",
                        "bash -c 'git log'",
                        "bash -c", "bash", "bash scripts/x.sh", "bash -n scripts/x.sh",
                        "while read -r x; do echo $x; done",
                        "{ echo a; }", "time git status", "if", "! grep push x", "echo done git push",
                        "git log > a 2>&1; (cd x); git status"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_a_comment_hides_only_itself(self):
        for command in ("git status # check\ngit push", "# it's time\ngit push", "curl x/a#b && git push",
                        "echo '#' ; git push", "echo \\# ; git push", "ls # a \\\ngit push", "echo $# && git push",
                        "echo $(date)#1 && git push", "echo \\;#; git push", "echo a\\ #b && git push",
                        "echo a \\\n# it's\ngit push", "(ls) # a\ngit push",
                        "bash -c 'ls # a\ngit push'"):
            self.assertIn("Blocked git push", self.blocked(bash(command)) or "", command)
        for command in ("git status # git push", "git status # it's fine; git push", "#git push", "ls;#git push",
                        "echo 'a # b' # git push"):
            self.assertIsNone(self.blocked(bash(command)), command)
        self.assertEqual(guard.segments("a b#c '#d' \"e # f\" # g"), [["a", "b#c", "#d", "e # f"]])

    def test_a_shell_script_file_keeps_the_other_rules(self):
        self.assertIn("--agent claude", self.blocked(bash("bash start.sh --agent claude")))
        self.assertIn("--agent claude", self.blocked(bash("bash -c 'echo a' --agent claude")))
        self.assertIn("raw access", self.blocked(bash("bash read.sh .state/manager.sqlite3")))

    def test_refusals_name_antigravity_for_verification_and_the_codex_app_for_merge(self):
        commit = self.blocked(bash("git commit -m x"))
        self.assertIn("verification to Antigravity", commit)
        self.assertIn("codex-verify", commit)
        self.assertIn("merge to the Codex App", commit)
        merge = self.blocked(bash("gh pr merge 5 --squash"))
        self.assertIn("only the Codex App merges", merge)
        self.assertIsNone(self.blocked(bash("python3 -m contract_master antigravity-verify /srv/c p.md s.json o.json")))

    def test_raw_verifier_runs_are_blocked_and_the_wrappers_allowed(self):
        for command in ("agy --sandbox --print=x", "/home/x/.local/bin/agy models", "FOO=1 agy usage",
                        "codex exec review < /dev/null", "timeout 60 /home/x/.local/bin/codex exec -s read-only x",
                        "codex review --base main", "codex e x",
                        "codex -m gpt-6-luna exec x", "cd /srv/c && codex exec x", "env A=1 codex --cd /srv exec x",
                        'codex exec "Review this diff.\nRun the checks." < /dev/null'):
            reason = self.blocked(bash(command))
            self.assertIsNotNone(reason, command)
            self.assertIn("antigravity-verify", reason)
            self.assertIn("codex-verify", reason)
        for command in ("python3 -m contract_master antigravity-verify /srv/c p.md s.json o.json",
                        "python3 -m contract_master codex-verify /srv/c p.md s.json o.json",
                        "codex --version", "codex login status", "grep -n agy docs/operations/orca.md",
                        "echo codex exec"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_quoted_newlines_stay_inside_one_word(self):
        review = 'printf "Review this diff.\nRun git diff and the registered checks." > /dev/null'
        self.assertIsNone(self.blocked(bash(review)))
        self.assertEqual(guard.segments(review)[0][:2], ["printf", "Review this diff.\nRun git diff and the registered checks."])
        self.assertIsNone(self.blocked(bash("echo 'a\ngit commit'")))
        self.assertIsNotNone(self.blocked(bash("git status\ngit commit -m x")))
        self.assertIsNotNone(self.blocked(bash('echo "a\nb"\ngit push')))
        self.assertIsNotNone(self.blocked(bash("cd x &&\ngit commit -m x")))

    def test_worker_start_must_target_a_registered_runner(self):
        ok = "orca orchestration worker-start --task t --on rh1-d3 --agent opencode2 --json"
        self.assertIsNone(self.blocked(bash(ok)))
        self.assertIsNone(self.blocked(bash("$ORCA orchestration worker-start --on=rh1-d3 --agent=opencode2")))
        for command in ("orca orchestration worker-start --task t --worktree current --agent opencode2",
                        "orca orchestration worker-start --on rh1-d3 --agent claude",
                        "orca orchestration worker-start --on old --agent opencode1",
                        ok + " & orca orchestration worker-start --environment local --agent codex"):
            reason = self.blocked(bash(command))
            self.assertIsNotNone(reason, command)
        self.assertIn("--on rh1-d3 --agent opencode2", self.blocked(bash("orca orchestration worker-start")))
        self.assertIsNotNone(self.blocked(bash("timeout 60 orca orchestration worker-start --agent codex")))
        self.assertIn("--agent None", self.blocked(bash("orca orchestration worker-start --on rh1-d3 --agent")))

    def test_only_a_complete_enabled_deepseek_runner_is_registered(self):
        start = "orca orchestration worker-start --on rh1-d3"
        runner = json.loads((self.root / "config/deepseek.json").read_text())
        for change, command in (({"role": "verifier"}, start + " --agent opencode2"),
                                ({"agent": None}, start),
                                ({"environment": None}, "orca orchestration worker-start --agent opencode2")):
            with self.subTest(change=change):
                (self.root / "config/deepseek.json").write_text(json.dumps({**runner, **change}))
                self.assertIn("(none enabled)", self.blocked(bash(command)))

    def test_orca_options_do_not_hide_a_worker_start(self):
        for command in ("orca orchestration --json worker-start --on local --agent codex",
                        "orca --json orchestration worker-start --agent codex",
                        "orca --environment x orchestration --environment y worker-start --agent codex",
                        "$ORCA orchestration --pairing-code c worker-start --agent codex",
                        "orca orchestration --on local worker-start --agent codex"):
            self.assertIn("registered DeepSeek runner", self.blocked(bash(command)) or "", command)
        for command in ("orca orchestration --json worker-start --on rh1-d3 --agent opencode2",
                        "orca orchestration --json worker-list", "orca orchestration", "orca --json"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_worker_start_as_an_argument_is_not_a_launch(self):
        for command in ("rg worker-start docs/operations/orca.md", "echo worker-start",
                        "grep -n 'orchestration worker-start' docs/operations/orca.md",
                        "orca skills get orchestration --reference worker-start"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_raw_manager_database_access_is_blocked(self):
        for command in ("sqlite3 -readonly .state/manager.sqlite3 'select * from outbox'",
                        "cd /m && sqlite3 x.db .tables",
                        "/usr/bin/sqlite3 db",
                        "python3 -c \"import sqlite3; sqlite3.connect('.state/manager.sqlite3')\"",
                        "cat .state/manager.sqlite3 | strings",
                        "timeout 5 sqlite3 .state/manager.sqlite3",
                        "python3 -m sqlite3 .state/manager.sqlite3",
                        "tar -m contract_master -f .state/manager.sqlite3"):
            reason = self.blocked(bash(command))
            self.assertIsNotNone(reason, command)
            self.assertIn("outbox-list", reason)
        for command in ("python3 -m contract_master tasks", "python3 -m contract_master outbox-list",
                        "python3 -m contract_master --database .state/manager.sqlite3 show task-1",
                        "grep -n sqlite3 contract_master/store.py", "python3 -m contract_master.guard"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_no_handoff_to_claude(self):
        self.assertIsNotNone(self.blocked(bash('orca worktree create --name x --agent claude --prompt "do it"')))
        self.assertIsNotNone(self.blocked(bash("orca automations edit x --provider=claude-code")))

    def test_unreadable_registry_and_commands_fail_closed(self):
        (self.root / "config/registry.json").write_text("{")
        self.assertIn("registry", self.blocked(bash("orca orchestration worker-start --on rh1-d3 --agent opencode2")))
        self.assertIsNotNone(self.blocked(bash("orca orchestration worker-start --spec 'unterminated")))
        for command in ("git push 'unterminated", "gh pr merge 5 'unterminated", "sqlite3 'unterminated",
                        "codex exec 'unterminated", "agy --print 'unterminated", "orca x --agent 'claude",
                        "orca x --provider 'claude"):
            self.assertIn("cannot parse", self.blocked(bash(command)) or "", command)
        self.assertIsNone(self.blocked(bash("echo 'unterminated")))
        self.assertIsNotNone(self.blocked(bash("orca linear save-issue --title 'unterminated")))

    def test_orca_global_options_before_linear_are_skipped(self):
        self.assertIsNotNone(self.blocked(bash("orca --json linear save-issue --title x")))
        self.assertIsNone(self.blocked(bash("orca --json linear issue T-1")))

    def test_any_linear_mcp_server_name_is_guarded(self):
        for tool in ("mcp__linear-server__save_issue", "mcp__LINEAR__save_issue"):
            self.assertIsNotNone(self.blocked({"tool_name": tool, "tool_input": {}}), tool)
        self.assertIsNone(self.blocked({"tool_name": "mcp__linear-server__get_issue", "tool_input": {}}))

    def test_linear_mcp_writes_are_blocked(self):
        for name in ("save_issue", "save_comment", "delete_comment"):
            self.assertIsNotNone(self.blocked({"tool_name": "mcp__claude_ai_Linear__" + name, "tool_input": {}}), name)
        for name in ("get_issue", "list_comments", "search_documentation"):
            self.assertIsNone(self.blocked({"tool_name": "mcp__claude_ai_Linear__" + name, "tool_input": {}}), name)

    def test_current_linear_mcp_reads_pass(self):
        for server in LINEAR_SERVERS:
            for name in LINEAR_READS:
                with self.subTest(server=server, tool=name):
                    self.assertIsNone(self.blocked({"tool_name": server + name, "tool_input": {}}))

    def test_current_linear_mcp_writes_are_blocked(self):
        for server in LINEAR_SERVERS:
            for name in LINEAR_WRITES:
                with self.subTest(server=server, tool=name):
                    self.assertIsNotNone(self.blocked({"tool_name": server + name, "tool_input": {}}))

    def test_unknown_linear_mcp_names_are_blocked(self):
        for name in ("FrobnicateIssue", "Listen", "Getaway", "get", "List", "CheckOffIssue",
                     "CheckTriageResponsibilityAndAssign", "searchEntities", "",
                     "GetOrCreateIssue", "GetAndDeleteIssue", "ListAndArchive", "ReadAndMarkInbox"):
            with self.subTest(tool=name):
                self.assertIsNotNone(self.blocked({"tool_name": "mcp__linear__" + name, "tool_input": {}}))

    def test_github_mcp_tools_only_read(self):
        for server in ("mcp__github__", "mcp__github-mcp__", "mcp__claude_ai_GitHub__"):
            for name in ("merge_pull_request", "push_files", "create_or_update_file", "delete_file",
                         "create_pull_request",
                         "update_pull_request_branch", "pull_request_review_write", "issue_write", "get", "",
                         "mergePullRequest", "mark_all_notifications_read", "actions_run_trigger", "projects_write"):
                with self.subTest(server=server, tool=name):
                    self.assertIn("GitHub", self.blocked({"tool_name": server + name, "tool_input": {}}) or "")
            for name in ("get_file_contents", "list_commits", "search_code", "pull_request_read", "issue_read",
                         "actions_get", "projects_list"):
                with self.subTest(server=server, tool=name):
                    self.assertIsNone(self.blocked({"tool_name": server + name, "tool_input": {}}))

    def test_orca_linear_writes_are_blocked(self):
        for command in ("orca linear save-issue --title x", "orca-ide linear label remove T-1 x",
                        "/usr/bin/orca linear status set T-1 --to Done", "cd x && orca linear relation add a b"):
            self.assertIsNotNone(self.blocked(bash(command)), command)
        for command in ("orca linear issue T-1", "orca linear --workspace ws issue T-1", "orca linear -h",
                        "orca linear list-issues", "orca linear team labels",
                        "orca linear", "orca linear --help", "orca linear --help save-issue",
                        "echo orca linear save-issue",
                        "python3 -m contract_master flush-one", "python3 -m contract_master flush"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_wrapped_and_env_orca_linear_writes_are_blocked(self):
        blocked = (
            '"$ORCA_CLI_COMMAND" linear status set TEST-1 --to Done',
            '${ORCA_CLI_COMMAND:-orca-ide} linear save-issue --title x',
            "$ORCA linear label remove TEST-1 needs-approval",
            "env orca-ide linear label remove TEST-1 needs-approval",
            "env -u FOO BAR=1 /usr/local/bin/orca-ide linear save-comment --body x",
            "timeout 30 orca-ide linear save-issue --title x",
            "timeout -s KILL 30s orca-ide linear relation add a b",
            "nohup orca-ide linear status set TEST-1 --to Done",
            "nice -n 5 orca-ide linear comment add TEST-1 --body x",
            "orca-ide linear --json save-issue --title x",
            "env orca-ide --json linear --workspace ws status set TEST-1 --to Done",
            "timeout 30 git commit -m x",
            "env gh pr merge 5 --squash",
        )
        for command in blocked:
            self.assertIsNotNone(self.blocked(bash(command)), command)
        allowed = (
            '"$ORCA_CLI_COMMAND" linear issue TEST-1',
            "env orca-ide linear list-issues --project p",
            "timeout 30 orca-ide linear team labels",
            "orca-ide linear --json issue TEST-1",
            "env python3 -m contract_master flush-one",
            "env python3 -m contract_master flush",
        )
        for command in allowed:
            self.assertIsNone(self.blocked(bash(command)), command)
        live = self.lease_database()
        env = dict(os.environ, **{guard.DATABASE_ENV: str(live)})
        for command, expected in (('"$ORCA_CLI_COMMAND" linear status set TEST-1 --to Done', 2),
                                  ("env orca-ide linear label remove TEST-1 needs-approval", 2),
                                  ('"$ORCA_CLI_COMMAND" linear issue TEST-1', 0)):
            result = subprocess.run([sys.executable, "-m", "contract_master.guard"], cwd=ROOT,
                                    capture_output=True, text=True, input=json.dumps(bash(command)), env=env)
            self.assertEqual(result.returncode, expected, command + ": " + result.stderr)

    def test_a_wrapper_is_looked_through_only_when_it_runs_something(self):
        for command in ("env -S 'git push'", "env -i A=1 git push", "nice -n5 git push", "command git push",
                        "timeout -k 5 60 nohup git push", "exec -a x git push", "nohup -- git push",
                        "timeout -- 5 git push"):
            self.assertIn("Blocked git push", self.blocked(bash(command)) or "", command)
        for command in ("env", "env A=1", "env -u", "env -S", "A=1", "timeout 5", "nohup",
                        "command -v agy", "command -V agy"):
            self.assertIsNone(self.blocked(bash(command)), command)

    def test_a_redirection_does_not_end_a_command(self):
        self.assertEqual(guard.segments("a 2>&1 b; c"), [["a", "2", ">&", "1", "b"], ["c"]])
        self.assertIsNotNone(self.blocked(bash("cat <(git push)")))

    def test_a_monitor_command_is_checked_like_bash(self):
        command = "while true; do git push; sleep 30; done"
        self.assertIn("Blocked git push", self.blocked({"tool_name": "Monitor", "tool_input": {"command": command}}))
        for tool_input in ({"command": "tail -f x.log"}, {"ws": {"url": "wss://example.com"}}):
            self.assertIsNone(self.blocked({"tool_name": "Monitor", "tool_input": tool_input}))

    def test_other_tools_pass(self):
        self.assertIsNone(self.blocked({"tool_name": "mcp__docs__create_page", "tool_input": {}}))
        self.assertIsNone(self.blocked({"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}}))

    def test_real_registry_allows_the_configured_runner(self):
        runner = json.loads((ROOT / "config/deepseek-runner.json").read_text())
        self.assertIn((runner["environment"], runner["agent"]), guard.allowed_runners())

    def test_instabox_runner_ships_disabled_and_unreferenced(self):
        runner = json.loads((ROOT / "config/instabox-runner.json").read_text())
        self.assertEqual((runner["role"], runner["environment"], runner["agent"]),
                         ("deepseek", "instabox-worker", "opencode2"))
        self.assertIs(runner["enabled"], False)
        self.assertTrue(runner["instabox_box"].startswith("orca-cmw-"))
        self.assertNotIn(("instabox-worker", "opencode2"), guard.allowed_runners())

    def test_an_enabled_instabox_runner_is_allowed_beside_the_first(self):
        registry = json.loads((self.root / "config/registry.json").read_text())
        registry["repositories"]["e/f"] = {"runner_config": "config/instabox.json"}
        (self.root / "config/registry.json").write_text(json.dumps(registry))
        (self.root / "config/instabox.json").write_text(json.dumps(
            {"role": "deepseek", "enabled": True, "environment": "instabox-worker", "agent": "opencode2",
             "instabox_box": "orca-cmw-worker"}))
        for env in ("rh1-d3", "instabox-worker"):
            self.assertIsNone(self.blocked(bash(f"orca orchestration worker-start --on {env} --agent opencode2")))
        self.assertIsNotNone(self.blocked(bash("orca orchestration worker-start --on instabox-worker --agent claude")))

    def test_coordinator_prompt_names_the_configured_runner(self):
        runner = json.loads((ROOT / "config/deepseek-runner.json").read_text())
        # The core prompt names the phase file; worker-start lives in its Dispatch section.
        prompt = "".join((ROOT / "docs/operations" / name).read_text()
                         for name in ("coordinator-prompt.md", "coordinator-phases.md"))
        self.assertIn(f"--on {runner['environment']}", prompt)
        stale = {"rh1-d3", "alma-worker"} - {runner["environment"]}
        for environment in stale:
            self.assertNotIn(f"--on {environment}", prompt)

    def test_only_read_only_subagents_run(self):
        for kind in ("Explore", "Plan", "web-fetch"):
            self.assertIsNone(self.blocked({"tool_name": "Agent", "tool_input": {"subagent_type": kind}}), kind)
        for tool_input in ({"subagent_type": "general-purpose"}, {"subagent_type": "claude"},
                           {"subagent_type": "fork"}, {"prompt": "implement it"}):
            self.assertIsNotNone(self.blocked({"tool_name": "Agent", "tool_input": tool_input}), tool_input)
        self.assertIsNotNone(self.blocked({"tool_name": "Task", "tool_input": {"subagent_type": "general-purpose"}}))
        # A workflow script names its agents in code, so the guard cannot tell read-only ones apart.
        self.assertIn("Workflow", self.blocked({"tool_name": "Workflow", "tool_input": {"script": "agent('x')"}}))

    def lease_database(self, minutes=60):
        path = self.root / "state/manager.sqlite3"
        TurnLease(Store(path)).start(minutes)
        return path

    def test_turn_lease_gates_the_guard(self):
        self.assertFalse(guard.turn_active(self.root / "missing.sqlite3"))
        (self.root / "junk.sqlite3").write_text("not a database")
        self.assertFalse(guard.turn_active(self.root / "junk.sqlite3"))
        database = self.lease_database()
        self.assertTrue(guard.turn_active(database))
        self.assertFalse(guard.turn_active(database, clock=lambda: time.time() + 2 * 3600))
        empty = self.root / "empty/manager.sqlite3"
        Store(empty)
        self.assertFalse(guard.turn_active(empty))
        with mock.patch.object(guard, "DATABASE", database), mock.patch.dict(os.environ):
            os.environ.pop(guard.DATABASE_ENV, None)
            self.assertTrue(guard.turn_active())
            os.environ[guard.DATABASE_ENV] = str(empty)
            self.assertFalse(guard.turn_active())

    def test_main_exit_codes(self):
        live, idle = self.lease_database(), self.root / "none.sqlite3"
        push = json.dumps(bash("git push"))
        self.assertEqual(guard.main(io.StringIO(push), io.StringIO(), idle), 0)
        self.assertEqual(guard.main(io.StringIO("not json"), io.StringIO(), idle), 0)
        self.assertEqual(guard.main(io.StringIO("not json"), io.StringIO(), live), 2)
        self.assertEqual(guard.main(io.StringIO("[]"), io.StringIO(), live), 2)
        self.assertEqual(guard.main(io.StringIO(json.dumps({"tool_name": "Read"})), io.StringIO(), live), 0)
        for database, code in ((live, 2), (idle, 0)):
            environment = dict(os.environ, **{guard.DATABASE_ENV: str(database)})
            result = subprocess.run([sys.executable, "-m", "contract_master.guard"], cwd=ROOT, capture_output=True,
                                    text=True, input=push, env=environment)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual("Blocked git push" in result.stderr, code == 2)

    def test_a_call_the_guard_fails_on_is_blocked_only_during_a_turn(self):
        live, idle = self.lease_database(), self.root / "none.sqlite3"
        for event in (bash("env -S \"it's\""), bash(5), {"tool_name": 5}, {"tool_name": "Bash", "tool_input": "x"}):
            with self.subTest(event=event):
                stderr = io.StringIO()
                self.assertEqual(guard.main(io.StringIO(json.dumps(event)), stderr, live), 2)
                self.assertIn("could not check this call", stderr.getvalue())
                self.assertEqual(guard.main(io.StringIO(json.dumps(event)), io.StringIO(), idle), 0)

    def test_shared_settings_load_the_guard(self):
        settings = json.loads((ROOT / ".claude/settings.json").read_text())
        entry = settings["hooks"]["PreToolUse"][0]
        self.assertEqual(set(entry["matcher"].split("|")), guard.EDIT_TOOLS | guard.AGENT_TOOLS
                         | guard.COMMAND_TOOLS | {"Workflow", guard.LINEAR_MCP_MATCHER, guard.GITHUB_MCP_MATCHER})
        for tool in ("mcp__github-mcp__push_files", "mcp__claude_ai_GitHub__merge_pull_request", "Workflow",
                     "Monitor"):
            self.assertTrue(re.fullmatch(entry["matcher"], tool), tool)
        self.assertIn("python3 -m contract_master.guard", entry["hooks"][0]["command"])
        self.assertFalse((ROOT / ".claude/coordinator-settings.json").exists())


if __name__ == "__main__":
    unittest.main()
