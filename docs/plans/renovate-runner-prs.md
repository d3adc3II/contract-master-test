# Renovate pull requests for registered repositories: implementation plan (D3S-191)

> Manual manager change. Claude implements it in the owner's chat session, test first
> (`docs/policies/superpowers.md`, "Manual manager changes"). Steps use `- [ ]` checkboxes.

**Goal:** the runner opens Renovate's weekly patch/minor group as a pull request in the repositories
listed in `pull_requests` (subscription-tracker only), and keeps everything else behind dashboard approval.

**Architecture:** `scripts/renovate_run.py` splits each installation into a dashboard run (as today) and,
when `pull_requests` is set, a second run with its own token, container, log and forced settings.
`judge()` accepts open App pull requests only in the second run and only on `renovate/` branches.

**Tech stack:** Python 3 stdlib, rootless podman, Renovate 45.39.2 (pinned by digest).

**Spec:** [Renovate runner, "Pull requests for registered repositories"](renovate-runner.md#pull-requests-for-registered-repositories-d3s-191).

## Global constraints

- Exactly one repository gets pull requests: `d3hl/subscription-tracker`.
- Dashboard-only runs keep today's token, settings, container name `renovate-<owner>` and log `<owner>.log`.
- The pull-request run uses container `renovate-<owner>-pr` and log `<owner>-pr.log`.
- A dry run (no `--live`) mints only read tokens, whatever `pull_requests` says.
- Forced for the pull-request run: `platformCommit: "enabled"`, `enabledManagers: ["npm"]`,
  `automerge: false`, the full `vulnerabilityAlerts` object, and no top-level `dependencyDashboardApproval`.
- Update types kept behind approval: `major`, `pin`, `digest`, `pinDigest`, `lockFileMaintenance`,
  `lockfileUpdate`, `rollback`, `bump`, `replacement` (Renovate 45.39.2 `lib/config/types.ts`).

## Review focus

1. A `pull_requests` entry not in that installation's `repositories`: refused before any token or run (Task 1).
2. An App pull request on a branch that is not `renovate/…` in a pull-request repository: a problem (Task 2).
3. An App pull request in a dashboard-only repository of the same organization: still a problem (Task 2).
4. A pull-request repository without an enabled `dependency_review` block in the registry: the config test fails (Task 3).
5. The pull-request token's repository list: exactly the `pull_requests` names, never the dashboard ones (Task 1).

---

### Task 1: Split runs, tokens and forced settings

**Files:** modify `scripts/renovate_run.py`; test `tests/test_renovate_run.py`.

**Interfaces (produces):**
- `mint(app, installation_id, repos, live, pull_requests, http, key_reader, signer) -> str`
- `lanes(installation) -> list[tuple[str, list[str], bool]]`: `(label, repo names, pull_requests)`;
  label `<owner>` or `<owner>-pr`; an empty lane is left out; raises `ValueError` naming any
  `pull_requests` entry not in `repositories`.
- `forced(config, pull_requests) -> dict`: `config["force"]` for a dashboard lane; for a
  pull-request lane, `config["force"]` without `dependencyDashboardApproval`, updated with
  `config["pull_request_force"]`.
- `execute(config, label, repos, token, live, force, logs, run)`: container `renovate-<label>`,
  log `<label>.log`, `settings["force"] = force`.

- [x] **Step 1: Write the failing tests.** Test config gains `"pull_requests": ["b"]` on installation
  `one` and `"pull_request_force": {"platformCommit": "enabled"}`; `CONFIG["force"]` becomes
  `{"automerge": False, "dependencyDashboardApproval": True}`. `World.logs` gets
  `"one": finished("one/a")`, `"one-pr": finished("one/b")`. New tests:
  - `test_pull_request_repositories_run_in_their_own_container`: three runs; names `renovate-one`,
    `renovate-one-pr`, `renovate-two`; settings `repositories` `["one/a"]`, `["one/b"]`, `["two/c"]`.
  - `test_pull_request_token_writes_code_only_for_those_repositories_when_live`: the POST for the
    `-pr` run has `repositories == ["b"]` and write set `{"contents", "pull_requests", "issues"}`;
    the dashboard POST for `one` has `repositories == ["a"]` and write set `{"issues"}`.
  - `test_dry_run_tokens_are_read_only_for_pull_request_repositories_too`: `live=False`, no
    permission equals `"write"` in any POST.
  - `test_pull_request_run_forces_its_own_settings`: `-pr` settings `force ==
    {"automerge": False, "platformCommit": "enabled"}`; dashboard settings `force == CONFIG["force"]`.
  - `test_pull_request_repository_outside_the_installation_is_refused`: `pull_requests: ["z"]` →
    `report["ok"]` False, an error names `one/z`, `world.runs` and POSTs for owner `one` are empty,
    `two/c` still has no problems.
  - `test_log_level_can_be_raised_for_a_proof_run`: with `RENOVATE_RUN_LOG_LEVEL=debug` in the
    environment (`unittest.mock.patch.dict(os.environ)`), every run's `env["LOG_LEVEL"] == "debug"`;
    without it, `"info"`.
  - Update `test_live_run_is_not_a_dry_run_and_never_onboards` and the token-coverage test for the split.
- [x] **Step 2:** `python3 -m unittest tests.test_renovate_run -v` → the new tests FAIL.
- [x] **Step 3:** implement `lanes`, `forced`, and the new `mint`/`execute` signatures; `run_all`
  loops over lanes, keeping one report row per repository and per-lane errors prefixed `<label>: `.
  A `ValueError` from `lanes` becomes one error for that owner and its repositories report
  "did not finish".
- [x] **Step 4:** the module's tests PASS.
- [x] **Step 5:** commit "Run Renovate's pull-request repositories with their own token and settings (D3S-191)".

### Task 2: Judge pull requests by lane and branch

**Files:** modify `scripts/renovate_run.py`; test `tests/test_renovate_run.py`.

**Interfaces:** consumes Task 1's lanes. Produces `judge(lines, read_issues, read_pulls, live, pull_requests)`;
`read_pulls()` GETs `/repos/<repo>/pulls?state=open&per_page=100` and keeps those whose
`user.login == slug + "[bot]"`.

- [x] **Step 1: Write the failing tests.** `World` answers `/pulls` from `self.pulls` (default `[]`
  per repository), each `{"html_url", "head": {"ref"}, "user": {"login": "bot[bot]"}}`.
  - `test_renovate_branch_pull_request_is_fine_in_a_pull_request_repository`: `one/b` has an App PR on
    `renovate/weekly-minor-and-patch-updates` (also listed in its issues with `pull_request`) →
    `ok` True, `one/b` problems `[]`.
  - `test_other_branch_pull_request_fails_in_a_pull_request_repository`: ref `fix/x` → problem
    contains its `html_url`.
  - `test_pull_request_in_a_dashboard_repository_of_the_same_organization_still_fails`: App PR in
    `one/a` issues → problem contains its URL.
  - `test_unreadable_pull_requests_fail_that_repository`: `/pulls` for `one/b` raises `ProviderError`
    → problem "could not read its pull requests".
- [x] **Step 2:** the new tests FAIL.
- [x] **Step 3:** implement; in a pull-request lane, issue entries with `pull_request` are ignored
  (pulls carry the branch) and each pull whose `head.ref` does not start with `renovate/` is a problem.
- [x] **Step 4:** the module's tests PASS.
- [x] **Step 5:** commit "Accept Renovate pull requests only on renovate/ branches in their repositories (D3S-191)".

### Task 3: Config and docs

**Files:** modify `config/renovate-runner.json`, `docs/operations/orca.md` ("Renovate runner" and
"Merging Renovate's pull requests"), `scripts/renovate_run.py` docstring; test `tests/test_renovate_run.py`
(`RenovateRunnerConfigTests`).

- [x] **Step 1: Write the failing tests.**
  - `test_pull_request_repositories_have_an_enabled_dependency_review`: every `owner/name` in any
    `pull_requests` is in that installation's `repositories` and has `dependency_review.enabled` True;
    the set equals `{"d3hl/subscription-tracker"}`.
  - `test_pull_request_force_keeps_everything_but_patch_and_minor_behind_approval`:
    `platformCommit == "enabled"`, `enabledManagers == ["npm"]`, no `dependencyDashboardApproval` or
    `automerge` key at its top level; `packageRules[0]` has the nine update types of Global constraints
    and `dependencyDashboardApproval` True; a rule `matchUpdateTypes == ["major"]` has
    `minimumReleaseAge == "30 days"`; the last rule has `matchUpdateTypes == ["minor", "patch"]`,
    `groupName == "weekly minor and patch updates"`, `dependencyDashboardApproval` False.
- [x] **Step 2:** they FAIL.
- [x] **Step 3:** add `"pull_requests": ["subscription-tracker"]` to the `d3hl` installation and
  `pull_request_force` as tested; update the docstring ("The token never allows…") and orca.md.
- [x] **Step 4:** full suite `python3 -m unittest discover -s tests -v` PASSES.
- [x] **Step 5:** commit "Open Renovate's patch/minor pull requests in subscription-tracker (D3S-191)".

### Task 4: Pull request and the gated rollout

- [x] Push the branch and open the PR (`Related to D3S-191`); Antigravity review and the Codex App
  merge, or the owner merges.
- [x] Review fixes (owner, 2026-12-19): `--pull-requests` switch, approval rules as ordinary
  `pull_request_rules` instead of forced, `/pulls` read in full. See the design.
- [ ] After merge, dry run with `RENOVATE_RUN_LOG_LEVEL=debug python3 scripts/renovate_run.py --pull-requests`: the
  subscription-tracker log shows the patch/minor branch without "pending approval", majors and lockfile
  maintenance pending, only the npm manager, and result `done`. Anything else: stop, back to design.
  Left open: no record of this dry run was found on 2026-12-20. The live run of 2026-12-19 showed the
  same facts: the patch/minor PR opened, lockfile maintenance pending approval, only npm, result `done`.
  The major (`hono` v5) was listed under "Pending Status Checks": Renovate tests the 30-day release age
  before approval (`lib/workers/repository/update/branch/index.ts:156-183`), so it needs approval after that.
- [x] The owner approves the first `--live --pull-requests` run, then changes the automation's command to
  it. Its first PR must be recorded eligible by `review-scan`. Done 2026-12-19: after the commit status
  fix (#187), subscription-tracker #23 opened, passed the `review-*` steps and merged.
- [ ] Two-week watch (2026-12-19 to 2027-01-02), then the next repository (a new owner decision).
