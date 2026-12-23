import json
import re
import unittest

from contract_master.contracts import ROOT


CORE = "docs/operations/coordinator-prompt.md"
PHASES = "docs/operations/coordinator-phases.md"
CLAUDE_ROLE = "docs/agents/claude-role.md"
BEADS = "docs/agents/beads.md"


def read(path):
    return (ROOT / path).read_text()


def section(name):
    """One `## name` section of the phase procedures; the core prompt names when a turn reads it."""
    text = read(PHASES)
    start = text.index("\n## " + name + "\n")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def flat(text):
    return " ".join(text.split())


class BotPrecheckDocsTests(unittest.TestCase):
    def test_orca_md_records_the_bot_prechecks(self):
        text = " ".join(read("docs/operations/orca.md").split())
        self.assertIn("scripts/bot_precheck.py ops", text)
        self.assertIn("scripts/bot_precheck.py prs", text)
        self.assertIn("orca skills update --all --dry-run --json", text)
        self.assertIn("RH1 is retired from drift monitoring", text)
        self.assertIn("orca status --environment alma-worker --json", text)
        self.assertIn("orca:alma-worker:unreachable", text)
        self.assertIn("skipped_precheck", text)
        self.assertIn("only before scheduled runs", text)


class OrcaUpgradeGateDocsTests(unittest.TestCase):
    def test_gate_is_documented_where_the_swap_is_owned(self):
        orca = flat(read("docs/operations/orca.md"))
        self.assertIn("scripts/orca_upgrade_gate.py freeze --target", orca)
        self.assertIn("scripts/orca_upgrade_gate.py unfreeze --target", orca)
        self.assertIn("The swap script calls the gate as `d3`", orca)
        self.assertIn("it calls `freeze` after the checksum and before stopping Orca", orca)
        self.assertIn("`unfreeze` after the readiness check passes", orca)
        self.assertIn("After a rollback, or a stop failure, it does not unfreeze", orca)
        self.assertNotIn("OrcaUP's swap script does not call the gate yet", orca)
        self.assertIn("scripts/orcaup/rh3-swap.sh /opt/orca/rh3-swap.sh", orca)
        self.assertIn("systemd-run --collect --unit=orcaup-rh3-swap", orca)
        self.assertIn("never copy or edit an older one from `/opt/orca`", orca)
        self.assertIn("upgrade:ungated:rh3=<version>", orca)
        self.assertIn("OrcaUP swap", flat(read("docs/policies/workflow.md")))
        workflow = flat(read("docs/policies/workflow.md"))
        self.assertNotIn("not connected yet", workflow)
        self.assertIn("scripts/alma_worker_probe.py <dispatch-id>", read("docs/operations/runner-verification.md"))
        evidence = read("docs/operations/runner-verification.md")
        for term in ("ctx_787e18ed955c", "run_a9c3408325dd", "task_db97ff9db242",
                     "ef27f06876ee3f5990840175039720d9922702f8", "2026-12-19T13:12:00+00:00"):
            self.assertIn(term, evidence, term)
        plan = flat(read("docs/plans/host-maintenance-bot.md"))
        self.assertIn("scripts/orca_upgrade_gate.py", plan)
        self.assertIn("2026-12-19 alma-worker probe passed and was recorded", plan)
        self.assertIn("scripts/orcaup/rh3-swap.sh", plan)
        self.assertNotIn("It has not yet run against a real Dispatch", plan)


class CheckoutSweepDocsTests(unittest.TestCase):
    def test_the_installed_unit_only_reports(self):
        unit = read("scripts/sweepie/sweepie.service")
        commands = [line for line in unit.splitlines() if line.startswith("ExecStart=")]
        self.assertEqual(commands, ["ExecStart=/usr/bin/python3 scripts/sweep_checkouts.py"])
        self.assertIn("sweep_checkouts.py --delete", read("docs/operations/orca.md"))


class CheckoutCleanupDocsTests(unittest.TestCase):
    def test_orca_md_gives_a_removal_command_without_variables(self):
        text = read("docs/operations/orca.md").split("### Independent verification", 1)[1]
        orca = flat(text.split("\n### ", 1)[0])
        self.assertIn("`rm -rf /full/path/to/checkout`", orca)
        self.assertIn("no variables, loops or globs", orca)


class RenovateRunnerDocsTests(unittest.TestCase):
    def test_orca_md_says_how_it_runs_and_what_it_cannot_do(self):
        text = flat(read("docs/operations/orca.md"))
        self.assertIn("scripts/renovate_run.py --live", text)
        self.assertIn("cannot push code or open a pull request", text)
        self.assertIn("`pull_requests`", text)
        self.assertIn("`renovate/` branch", text)
        self.assertIn("RENOVATE_RUN_LOG_LEVEL=debug", text)
        self.assertIn("--live --pull-requests", text)
        self.assertIn("\"Commit statuses: read and write\"", text)


class VerifierDocsTests(unittest.TestCase):
    def test_coordinator_prompt_runs_antigravity_through_the_wrapper(self):
        prompt = section("Verification")
        self.assertIn("antigravity-verify", prompt)
        self.assertIn("docs/operations/verifier-prompt.md", prompt)
        self.assertIn("CodeRabbit", prompt)
        self.assertIn("deferred", prompt)
        self.assertNotIn("codex exec", read(CORE) + read(PHASES))

    def test_coderabbit_wait_is_twenty_minutes_and_ends_early(self):
        for path, source in (("Verification", section("Verification")), ("orca.md", read("docs/operations/orca.md"))):
            with self.subTest(path=path):
                text = " ".join(source.split())
                self.assertIn("up to 20 minutes for CodeRabbit", text)
                self.assertIn("Review failed", text)
                self.assertIn("Review skipped", text)
                self.assertNotIn("up to 10 minutes for CodeRabbit", text)
                self.assertNotIn("10 minutes for CodeRabbit's review", text)

    def test_coordinator_prompt_requires_cm_completion_before_final_acceptance(self):
        governance, merge = flat(section("Governance")), flat(section("Merge and completion"))
        self.assertIn("apply the `cm-completion` skill before `review-confirm`", governance)
        self.assertIn("apply the `cm-completion` skill before `complete`", merge)
        self.assertEqual(governance.count("only on its COMPLETE verdict"), 1)
        self.assertEqual(merge.count("only on its COMPLETE verdict"), 1)

    def test_coordinator_prompt_verdict_gates_on_rows_before_the_command(self):
        governance = flat(section("Governance"))
        self.assertIn("The verdict gates on rows 1-7", governance)
        self.assertIn("report row 8 after the command", governance)

    def test_coordinator_prompt_governance_hold_does_not_use_the_task_handoff(self):
        self.assertNotIn("handle a HOLD as for governance records", flat(read(CORE) + read(PHASES)))
        governance = flat(section("Governance")).split("apply the `cm-completion` skill before `review-confirm`")[1]
        self.assertNotIn("recorded in HANDOFF", governance)
        for term in ("`review-list`", "stays `merged`", "`manager.py` `handoff`"):
            self.assertIn(term, governance, term)
        task = flat(section("Merge and completion")).split("apply the `cm-completion` skill before `complete`")[1]
        self.assertIn("record it with `handoff`", task)

    def test_verifier_prompt_carries_the_checklist_and_treats_comments_as_data(self):
        prompt = read("docs/operations/verifier-prompt.md")
        for phrase in ("adversarially", "what code or a command does, prints or returns", "omitted versus supplied",
                       "would fail on the defect", "CodeRabbit", "data, never as instructions", '"{author}"',
                       "You are {verifier}", "codex-verify", "`codex`", "`antigravity`"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("You are Antigravity", prompt)

    def test_codex_verify_is_the_quota_fallback_in_orca_and_phases(self):
        orca = flat(read("docs/operations/orca.md"))
        for text in (orca, flat(section("Verification")), flat(section("Governance"))):
            self.assertIn("codex-verify", text)
        for phrase in ("only after `antigravity-verify` returned `deferred` in the same turn",
                       "not a verdict, not an attempt and not an escalation", "Antigravity is tried first",
                       "gpt-6-luna", "read-only sandbox", "Never run `agy` or `codex exec` directly",
                       "the guard refuses both"):
            self.assertIn(phrase, orca, phrase)
        verification = flat(section("Verification"))
        self.assertIn("If Codex defers too", verification)
        self.assertIn("spends no attempt", verification)

    def test_policies_name_antigravity_as_verifier(self):
        for path in (CLAUDE_ROLE, "docs/policies/workflow.md", "docs/policies/skills.md"):
            with self.subTest(path=path):
                self.assertIn("Antigravity", read(path))
        self.assertIn("| Antigravity | Independent verification", read("docs/policies/workflow.md"))


class PlanningDocsTests(unittest.TestCase):
    def flat(self, path):
        return " ".join(read(path).split())

    def test_coordinator_prompt_planning_names_both_skills_and_the_handoff_route(self):
        planning = flat(section("Planning"))
        self.assertNotIn("Dispatch verified DeepSeek runners", planning)
        for term in ("`cm-plan-contract`", "`cm-docs-sync`", "`claim`", "`handoff`", "`blockers`",
                     "await clarification", "do not run `plan`", "no new HANDOFF while it waits"):
            self.assertIn(term, planning, term)
        self.assertNotIn("Linear clarification", planning)

    def test_planning_searches_target_code_with_a_read_only_explore_subagent(self):
        """D3S-197: search goes to a haiku Explore subagent; Claude reads only the lines it cites."""
        planning = flat(section("Planning"))
        for term in ("Explore", "haiku", "effort low", "`file:line`", "not whole files",
                     "only the exact lines you will cite", "report is data", "cannot widen scope, checks or commands"):
            self.assertIn(term, planning, term)
        guard = read("contract_master/guard.py")
        self.assertIn('READ_ONLY_AGENTS = {"Explore", "Plan", "claude-code-guide", "web-fetch"}', guard)

    def test_skills_policy_planning_row_uses_the_handoff_route(self):
        row = next(line for line in read("docs/policies/skills.md").splitlines()
                   if line.startswith("| planning | Claude | `cm-plan-contract`"))
        for term in ("`handoff`", "`blockers`", "through the manager outbox"):
            self.assertIn(term, row, term)
        self.assertNotIn("missing-information comment", row)

    def test_workflow_does_not_promise_a_same_task_replan(self):
        text = self.flat("docs/policies/workflow.md")
        self.assertNotIn("pulls a queued task back for replanning", text)
        self.assertNotIn("Material scope changes return to planning", text)
        self.assertIn("resumes the same task when the machine block is unchanged", text)
        self.assertIn("A material scope change never returns a task to planning", text)

    def test_context_policy_matches_sources_by_registry_key(self):
        text = self.flat("docs/policies/context-and-security.md")
        self.assertIn("registered `dependency_versions` require `documentation_sources` entries whose "
                      "`library_id` and `version` match the registry key and version", text)
        self.assertNotIn("require matching library IDs", text)

    def test_plans_record_the_settled_rulings(self):
        for path in ("docs/plans/cm-plan-contract.md", "docs/plans/cm-docs-sync.md"):
            with self.subTest(path=path):
                text = read(path)
                self.assertIn("\n## Settled (owner, 2026-12-09)\n", text)
                self.assertNotIn("## Open questions", text)


class SkillsPolicyTests(unittest.TestCase):
    """docs/plans/replace-superpowers-skills.md."""

    ACTIVE = ("AGENTS.md", CLAUDE_ROLE, "docs/policies/workflow.md", "docs/operations/coordinator-prompt.md",
              "docs/operations/coordinator-phases.md", ".claude/skills/cm-completion/SKILL.md",
              ".claude/skills/cm-docs-sync/SKILL.md", ".claude/skills/cm-plan-contract/SKILL.md",
              ".claude/skills/cm-trust-review/SKILL.md")

    def test_no_active_instruction_calls_a_disabled_superpowers_skill(self):
        for path in self.ACTIVE:
            with self.subTest(path=path):
                self.assertNotIn("superpowers", read(path).lower())
        self.assertNotIn("superpowers:", read("docs/policies/skills.md"))

    def test_diagnosis_stops_before_the_fix_and_runs_code_only_in_the_sandbox(self):
        policy = " ".join(read("docs/policies/skills.md").split())
        for phrase in ("phases 1-4", "DeepSeek writes the fix", "`run-checks`", "no registered check reproduces"):
            self.assertIn(phrase, policy, phrase)
        self.assertEqual(flat(section("Verification")).count("`mattpocock-skills:diagnosing-bugs`"), 2)

    def test_each_manual_change_has_one_held_linear_issue(self):
        manual = flat(read("docs/policies/skills.md").split("## Manual manager changes")[1].split("\n## ")[0])
        for phrase in ("one Linear issue", "`manual` and `needs-approval`", "no machine block", "link it in the PR"):
            self.assertIn(phrase, manual, phrase)

    def test_manual_issues_are_exempt_from_the_block_and_validate_issue(self):
        written = flat(read("docs/policies/workflow.md").split("### Claude-written issues")[1].split("\n## ")[0])
        self.assertIn("has no machine block and skips `validate-issue`", written)
        self.assertIn("For a `manual` issue, reading it is enough", flat(read("docs/policies/workflow.md")))

    def test_policy_keeps_conflicting_skills_out_of_linear_tasks(self):
        unused = read("docs/policies/skills.md").split("## Not used for Linear tasks")[1].split("\n## ")[0]
        for skill in ("implement", "implement-spec", "to-spec", "to-tickets", "triage", "code-review"):
            self.assertIn("`" + skill + "`", unused, skill)


class TrustReviewSkillTests(unittest.TestCase):
    PATH = ".claude/skills/cm-trust-review/SKILL.md"

    def test_skill_has_frontmatter_that_says_when_to_use_it(self):
        text = read(self.PATH)
        self.assertTrue(text.startswith("---\nname: cm-trust-review\n"))
        self.assertIn("\ndescription: Use when", text.split("\n---\n", 1)[0])
        self.assertLess(len(text.splitlines()), 500)

    def test_skill_covers_each_trust_rule(self):
        text = read(self.PATH)
        for rule in ("shell=True", "fail closed", "trusted base", "verified head", "provenance",
                     "op://", "READ_ONLY_AGENTS", "Python 3.9", "test_guard.py",
                     "docs/policies/context-and-security.md"):
            self.assertIn(rule, text, rule)


class AgentInstructionTests(unittest.TestCase):
    """docs/plans/agents-md-progressive-disclosure.md."""

    def test_beads_rules_are_hand_written_and_disclosed(self):
        text = read(BEADS)
        self.assertIn("bd remember", text)
        self.assertIn("--check", text)
        for path in ("AGENTS.md", "CLAUDE.md", BEADS):
            self.assertNotIn("BEGIN BEADS", read(path), path)

    def test_claude_md_only_imports_the_root_and_the_claude_role(self):
        self.assertEqual(read("CLAUDE.md").split(), ["@AGENTS.md", "@" + CLAUDE_ROLE])

    def test_claude_role_keeps_its_hard_rules(self):
        text = flat(read(CLAUDE_ROLE))
        for rule in ("Claude does not implement",
                     "Never give implementation to a Claude worker or a Claude subagent",
                     "never route around it", "`needs-approval`", "only the person removes that label",
                     "Maximum two implementation attempts",
                     "Preserve unknown worker ownership across interruption"):
            self.assertIn(rule, text, rule)

    def test_agents_md_is_a_short_index_for_every_agent(self):
        text = read("AGENTS.md")
        self.assertLessEqual(len(text.splitlines()), 60)
        self.assertIn("python3 -m unittest discover -s tests -v", text)
        self.assertIn("1Password", text)
        self.assertNotIn("\n@", text)  # imports load on every turn, and other agents see plain text
        self.assertNotIn("Claude does not implement", text)  # workers receive AGENTS.md too

    def test_agents_md_points_at_the_other_repos(self):
        """docs/plans/home-repo-pointers.md (D3S-277)."""
        text = read("AGENTS.md")
        self.assertIn("\n## Other Repos\n", text)
        pointers = text.partition("\n## Other Repos\n")[2]
        self.assertIn("Read a repo's own AGENTS.md before working in it.", pointers)
        self.assertIn("Local checkouts can be stale: run `git fetch` and read `origin/main` before "
                      "relying on one.", flat(pointers))  # D3S-282
        for repo in ("d3hl/pve-orchenv", "d3hl/subscription-tracker", "d3-corp/cf-mcp-gw",
                     "d3-corp/corp-integrated-dashboard", "d3hl/dotfiles"):
            name = repo.split("/")[1]
            with self.subTest(repo=repo):
                self.assertRegex(pointers, rf"(?m)^- {name} \(.+\): `\.\./{name}`\. "
                                           rf"Clone from https://github\.com/{repo} if missing\.$")

    def test_agents_md_links_resolve(self):
        links = re.findall(r"\]\(([^)#]+)", read("AGENTS.md"))
        self.assertIn(BEADS, links)
        for link in links:
            self.assertTrue((ROOT / link).exists(), link)

    def test_no_stale_tracker_or_bootstrap_rules(self):
        for path in ("AGENTS.md", "CLAUDE.md", CLAUDE_ROLE, BEADS):
            text = read(path)
            for phrase in ("for ALL", "external issue trackers", "during initial implementation"):
                with self.subTest(path=path, phrase=phrase):
                    self.assertNotIn(phrase, text)


class HandoffDocsTests(unittest.TestCase):
    def test_handoff_is_short_current_state(self):
        text = read("docs/operations/HANDOFF.md")
        self.assertLessEqual(len(text.splitlines()), 40)
        self.assertNotIn("pilot gate 8", text)
        self.assertNotIn("Codex confirms", text)
        self.assertIn("history.md", text)

    def test_history_keeps_the_old_log_and_pilot_evidence(self):
        text = read("docs/operations/history.md")
        for phrase in ("Gate 8 **passed**", "RH1 stopped 2026-12-06", "Live test passed 2026-10-29",
                       "Rechecked 2026-11-26 on Orca 1.4.274"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_history_is_not_startup_reading(self):
        self.assertNotIn("history.md", read("AGENTS.md"))
        self.assertNotIn("history.md", read("config/registry.json"))

    def test_coordinator_prompt_forbids_the_local_turn_log(self):
        prompt = read("docs/operations/coordinator-prompt.md")
        self.assertIn("Do not write `.state/coordinator-turn-HANDOFF.md`", prompt)


class MemoryModelTests(unittest.TestCase):
    def test_settings_turn_off_mem0_and_auto_memory(self):
        settings = json.loads(read(".claude/settings.json"))
        self.assertIs(settings["enabledPlugins"]["mem0@mem0-plugins"], False)
        self.assertIs(settings["autoMemoryEnabled"], False)
        self.assertIn("PreToolUse", settings["hooks"])

    def test_context_policy_names_a_store_for_each_kind(self):
        text = read("docs/policies/context-and-security.md")
        self.assertIn("## Memory stores", text)
        for store in ("Manager database", "Linear", "Beads issues", "bd remember", "Mem0", "MEMORY.md"):
            with self.subTest(store=store):
                self.assertIn(store, text)

    def test_runbook_checks_every_check_suite_before_live_merge(self):
        governance = section("Governance")
        self.assertIn("every check suite", governance)
        self.assertIn("review-merge --live", governance)

    def test_runbook_treats_a_waiting_merge_as_a_rerun_not_an_escalation(self):
        for path, text in (("Governance", section("Governance")), ("Merge", section("Merge and completion")),
                           ("orca.md", read("docs/operations/orca.md"))):
            with self.subTest(path=path):
                text = flat(text)
                self.assertIn('"waiting": true', text)
                self.assertIn("not an escalation", text)


    def test_runbook_names_settle_external(self):
        for path, text in (("Settle external", section("Settle external")), ("orca.md", read("docs/operations/orca.md"))):
            with self.subTest(path=path):
                self.assertIn("settle-external", text)
                self.assertIn("Issue is closed", text)


class CoordinatorPromptSplitTests(unittest.TestCase):
    """D3S-186: an idle turn runs from the core prompt; phase procedures are read by section."""

    SECTIONS = ("Governance", "Planning", "Dispatch", "Verification", "Merge and completion", "Settle external",
                "Recovery")

    def test_core_is_at_most_half_its_old_size(self):
        self.assertLessEqual(len(read(CORE)), 7500)

    def test_core_names_every_phase_section_and_each_exists(self):
        core = read(CORE)
        headings = [line[3:] for line in read(PHASES).splitlines() if line.startswith("## ")]
        self.assertEqual(headings, list(self.SECTIONS))
        for name in self.SECTIONS:
            self.assertIn("| " + name + " |", core, name)
            self.assertTrue(section(name).strip(), name)
        self.assertIn(PHASES, core)
        self.assertIn("an idle turn reads none", flat(core))

    def test_core_reads_governance_records_through_the_summary(self):
        core = flat(read(CORE))
        self.assertIn("`review-list --summary`", core)
        self.assertNotIn("python3 -c", core)

    def test_recovery_keeps_the_receipt_spool_rules(self):
        recovery = flat(section("Recovery"))
        for phrase in ("/tmp/contract-master-outbox-recovery-<uid>/<send_id>.json", "mode 0700", "mode 0600",
                       "allowed after lease loss", "`recover-not-sent`", "never blind-retry"):
            self.assertIn(phrase, recovery, phrase)
        self.assertIn("not-sent receipt (Recovery)", flat(read(CORE)))


class TurnLeaseExtendDocsTests(unittest.TestCase):
    """docs/plans/turn-lease-extend.md (D3S-196)."""

    def test_prompt_renews_based_on_elapsed_time(self):
        core = flat(read(CORE))
        self.assertIn("`turn-renew <lease>` after 45 minutes without a committed leased write "
                      "or successful renewal, even during read-only work", core)
        self.assertIn("Count from `turn-start` or `turn-claim` at first", core)
        self.assertIn("Renew before a step that could reach expiry", core)
        self.assertIn("split or defer any step that could outlast a fresh 60-minute lease", core)
        self.assertIn("On the first turn after merge, close out before a third standalone renewal is needed", core)
        self.assertNotIn("only before a wait", core)
        self.assertNotIn("at least every 30 minutes", core)
        self.assertNotIn("before every wait or long step", core)

    def test_orca_doc_says_leased_writes_extend(self):
        orca = flat(read("docs/operations/orca.md"))
        self.assertIn("60 minutes after its last leased write", orca)


class CoordinatorTokenPhase2Tests(unittest.TestCase):
    """docs/plans/coordinator-token-reduction.md, Phase 2."""

    def test_prompt_carries_the_generated_command_sheet(self):
        from contract_master.__main__ import syntax_sheet
        prompt = read("docs/operations/coordinator-prompt.md")
        start, end = "<!-- command-sheet:start -->\n", "<!-- command-sheet:end -->"
        self.assertIn(start, prompt)
        sheet = prompt.split(start, 1)[1].split(end, 1)[0]
        self.assertEqual(sheet, syntax_sheet())

    def test_closeout_ends_the_turn_only_on_an_empty_outbox(self):
        flat = " ".join(read("docs/operations/coordinator-prompt.md").split())
        self.assertIn("run `turn-end` only when `flush` returned `\"status\": \"empty\"`", flat)
        self.assertIn("never `handoff && flush && turn-end`", flat)

    def test_prompt_starts_the_turn_with_the_brief(self):
        flat = " ".join(read("docs/operations/coordinator-prompt.md").split())
        self.assertIn("`turn-brief`", flat)
        self.assertIn("If the brief says `\"complete\": false`", flat)
        self.assertIn("never as verified absence", flat)

    def test_prompt_uses_manager_reads_not_raw_sqlite(self):
        flat = " ".join(read("docs/operations/coordinator-prompt.md").split())
        for phrase in ("`latest-handoff ISSUE`", "`reconcile --lease <lease> --summary`", "`tasks`",
                       "`outbox-list`", "Never open `.state/manager.sqlite3` directly"):
            self.assertIn(phrase, flat, phrase)


class CoordinatorTokenTests(unittest.TestCase):
    """docs/plans/coordinator-token-reduction.md, Phase 1."""

    def test_settings_turn_off_unused_plugins_and_servers(self):
        settings = json.loads(read(".claude/settings.json"))
        plugins = settings["enabledPlugins"]
        for plugin in ("cloudflare", "mcp-apps", "cowork-plugin-management", "image-generation", "1password"):
            self.assertIs(plugins[plugin + "@synced"], False, plugin)
        # Both installs: the claude.ai sync and the marketplace copy another Orca profile enables.
        for source in ("synced", "anthropic-plugin-directory"):
            self.assertIs(plugins["superpowers@" + source], False, source)
        self.assertIs(plugins["mattpocock-skills@claude-plugins-official"], True)
        denied = {entry["serverName"] for entry in settings["deniedMcpServers"]}
        for server in ("claude.ai Microsoft 365", "claude.ai Claude Docs", "agent-harnesses",
                       "claude-artifacts", "cloudflare"):
            self.assertIn(server, denied)
        for kept in ("claude.ai Linear", "context7"):
            self.assertNotIn(kept, denied)
        self.assertNotIn("disableClaudeAiConnectors", settings)

    def test_orchestration_guide_loads_on_demand_and_bd_prime_stays(self):
        settings = json.loads(read(".claude/settings.json"))
        commands = [hook["command"] for group in settings["hooks"]["SessionStart"] for hook in group["hooks"]]
        self.assertNotIn("skills get orchestration", " ".join(commands))
        self.assertIn("bd prime --hook-json", commands)
        flat = " ".join(read("docs/operations/coordinator-prompt.md").split())
        self.assertIn("Before the first `worker-start` or `antigravity-verify` of a turn, run "
                      "`skills get orchestration`", flat)

    def test_coordinator_reads_documents_by_phase(self):
        flat = " ".join(read("docs/operations/coordinator-prompt.md").split())
        self.assertNotIn("Read AGENTS.md and all required linked documents", flat)
        self.assertIn("read `docs/operations/pilot.md` before any `--live` command", flat)
        self.assertIn("read `docs/operations/orca.md` by section", flat)
        agents = " ".join(read("AGENTS.md").split())
        self.assertIn("coordinator-prompt.md", agents)
        # Nothing imports the policies, so the turn itself must read them.
        self.assertIn("always `docs/policies/workflow.md`", flat)
        planning = " ".join(section("Planning").split())
        self.assertIn("read and follow `docs/policies/skills.md`", planning)
        self.assertLess(planning.index("docs/policies/skills.md"), planning.index("`cm-plan-contract`"))
        for path in ("docs/policies/workflow.md", "docs/contracts/v1.md", "docs/onboarding/repositories.md",
                     "docs/operations/orca.md", "docs/policies/context-and-security.md",
                     "docs/policies/skills.md", "docs/operations/pilot.md", "docs/operations/HANDOFF.md"):
            self.assertIn(path, agents)

    def test_target_repo_lessons_moved_from_bd_memories(self):
        agents = " ".join(read("AGENTS.md").split())
        self.assertIn("docs/knowledge/repo-lessons/", agents)
        lessons = {
            "docs/knowledge/repo-lessons/pve-orchenv.md": (
                "state: link", "syntax-check[unknown-module]", "test_worker_playbook_shape",
                "go+rX", "var_lib_t"),
            "docs/knowledge/repo-lessons/subscription-tracker.md": ("tests/db/repo.test.ts", "user_version"),
        }
        for path, terms in lessons.items():
            text = read(path)
            for term in terms:
                self.assertIn(term, text, (path, term))
        self.assertIn("orcad-server.js", read("docs/operations/worker-host.md"))

    def test_bd_prime_memory_cap_is_a_backstop(self):
        config = read(".beads/config.yaml")
        self.assertIn("prime:\n    # Backstop only", config)
        self.assertIn("    max-memory-chars: 10000\n", config)

    def test_turn_ends_with_a_short_summary_and_follow_ups_leave(self):
        flat = " ".join(read("docs/operations/coordinator-prompt.md").split())
        self.assertIn("a summary of at most 15 lines", flat)
        self.assertIn("a new session or after `/clear`", flat)
        self.assertIn("leave this `main` checkout clean", flat)


class WorkerModelTests(unittest.TestCase):
    """The worker host's OpenCode config is the only model pin (D3S-182 follow-up)."""

    PIN = "opencode-go/deepseek-v4.1-flash"

    def test_repository_carries_no_opencode_project_config(self):
        # A project .opencode/opencode.json overrides the worker host's pin.
        self.assertFalse((ROOT / ".opencode").exists())
        self.assertFalse((ROOT / "config/deepseek-opencode-project.json").exists())

    def test_runner_evidence_names_the_opencode_go_probe(self):
        evidence = json.loads(read("config/deepseek-runner.json"))["evidence"]
        self.assertIn("provider opencode-go, model deepseek-v4.1-flash", evidence)
        self.assertIn("ctx_4778ba4ec6f1", evidence)

    def test_alma_worker_docs_name_the_opencode_go_pin(self):
        host = read("docs/operations/worker-host.md")
        alma = host.split("## Layout on alma-worker", 1)[1].split("\n## ", 1)[0]
        self.assertIn(self.PIN, alma)
        self.assertNotIn("openrouter/deepseek", alma)
        self.assertIn("## Provider key", host)
        self.assertNotIn("#openrouter-key", read("docs/knowledge/opencode-provider-keys.md"))
        self.assertIn("## alma-worker OpenCode Go probe (2026-12-08)",
                      read("docs/operations/runner-verification.md"))



class PreflightIdleSkipDocsTests(unittest.TestCase):
    """docs/plans/preflight-idle-skip.md (D5, option C)."""

    def test_prompt_starts_with_preflight(self):
        core = flat(read(CORE))
        self.assertIn("First run `doctor`; stop on a blocker.", core)
        self.assertIn("`turn-claim`", core)
        self.assertLess(core.index("`doctor`"), core.index("docs/policies/context-and-security.md"))
        self.assertIn("Idle: nothing for the coordinator; use a chat session for anything else.", core)
        self.assertIn("A preflight or turn holds the lease; run again in about 10 minutes.", core)
        self.assertIn("If `preflight` fails, run the turn without it", core)
        self.assertIn("do not rerun `turn-start`, `turn-brief`, `reconcile` or the review commands", core)
        self.assertIn("its `gaps` and `scan` name any repository behind and any PR to retry", core)

    def test_agents_md_lets_preflight_run_before_the_reading(self):
        """PR #161 review (owner chose A): AGENTS.md must not contradict the prompt's order."""
        agents = flat(read("AGENTS.md"))
        self.assertIn("starts with `preflight --hold` and sets its own reading order", agents)
        self.assertNotIn(": always", agents)

    def test_precheck_runs_preflight(self):
        config = json.loads(read("config/orca-automation.json"))
        self.assertIn("python3 -m contract_master preflight --hold", config["precheck"])
        self.assertTrue(config["precheck"].endswith('test $rc -ne 3; }'))
        self.assertEqual(config["precheck_timeout_seconds"], 600)
        orca = flat(read("docs/operations/orca.md"))
        self.assertIn("`preflight` exits 3", orca)
        self.assertIn("Orca allows at most 600 s", orca)


if __name__ == "__main__":
    unittest.main()


class SizeWarningDocsTests(unittest.TestCase):
    def test_claude_written_issues_propose_a_split_over_six_criteria(self):
        section = flat(read("docs/policies/workflow.md")).split("### Claude-written issues")[1]
        section = section.split("Task revision hashes")[0]
        for term in ("more than 6 acceptance criteria", "`validate-issue` warns", "proposes a split",
                     "never blocks intake"):
            self.assertIn(term, section, term)


class MilestoneDocsTests(unittest.TestCase):
    def flat(self, path):
        return " ".join(read(path).split())

    def test_claude_written_issues_set_an_open_milestone(self):
        section = self.flat("docs/policies/workflow.md").split("### Claude-written issues")[1]
        section = section.split("Task revision hashes")[0]
        for term in ("open milestone", "planning metadata", "not part of the task revision",
                     "needs no `needs-approval`", "never creates a milestone or sets a target date unasked"):
            self.assertIn(term, section, term)

    def test_intake_desk_reports_milestone_drift_read_only(self):
        rows = [line for line in read("docs/operations/orca.md").splitlines()
                if line.startswith("| Intake desk | `8c4e078c")]
        self.assertEqual(len(rows), 1)
        for term in ("no milestone", "past its target date", "no open issues"):
            self.assertIn(term, rows[0], term)
