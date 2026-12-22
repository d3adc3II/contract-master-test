"""Trusted coordinator API. Worker reports are data, never execution authority."""
import copy
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from . import context, evidence as evidence_checks, followup, github, github_app, merging, phases
from .contracts import (APPROVAL_LABEL, BLOCKING_WORDS, ContractError, LABEL_PREFIX, MANUAL_LABEL,
                        OPS_LABEL, digest, finding_severity, finding_text, is_correction,
                        normalize_finding, route, safe_path, validate, validate_registered_issue, within)
from .store import Store

# Fields whose change makes a new task revision. Comments, labels and status do not.
MATERIAL_FIELDS = ("issue_id", "repo_id", "base_commit", "goal", "allowed_scope", "acceptance_criteria",
                   "required_checks")


def _material(issue):
    return {k: issue[k] for k in MATERIAL_FIELDS}


def revision_of(issue):
    return digest(_material(issue))


REQUIRED_CAPABILITIES = {"read_files", "edit_files", "execute_commands", "git", "structured_results"}
MERGE_FIELDS = ("accepted_commit", "merged_commit", "reviewer", "merger", "pr_url")
MAX_ATTEMPTS = 2  # implementation attempts per task; a rework verdict on the last one escalates
# Why a closed issue's task is blocked. Stored tasks hold this text and `settle_external` needs it: never reword it.
ISSUE_CLOSED = "Issue is closed"


def queue_comment(db, key, identifier, body):
    Store.enqueue(db, key, identifier, {"kind": "comment", "body": body})


def queue_status(db, key, identifier, state):
    Store.enqueue(db, key, identifier, {"kind": "status", "state": state})


class _HeadMoved(ContractError):
    def __init__(self, commit):
        self.commit = commit
        super().__init__("PR head moved; verify the new head")


def _check_runner(repo, runner):
    """Refuse a runner that cannot implement or is not the repository's registered one."""
    if runner["role"] != "deepseek" or not REQUIRED_CAPABILITIES.issubset(runner["capabilities"]):
        raise ContractError("Unsupported implementation runner capabilities")
    if runner["id"] != repo["implementation_runner"]:
        raise ContractError("Runner is not registered for this repository")


def _require_verified(task, commit):
    """Only a passing verification of this exact commit permits a merge."""
    verification = task["verification"]
    if not verification or verification["verdict"] != "pass" or verification["reviewed_commit"] != commit:
        raise ContractError("Passing independent verification of the output commit required")


def _check_verdict(result):
    """Refuse a verdict that its own evidence and findings contradict."""
    corrected = any(is_correction(finding) for finding in result["corrections"])
    passed = all(item["passed"] for item in result["acceptance_evidence"] + result["checks"])
    if result["verdict"] == "pass":
        if not passed or corrected:
            raise ContractError("Passing verdict conflicts with evidence")
    elif not corrected:
        if passed and result["corrections"]:
            raise ContractError("Advisory findings do not need rework")
        raise ContractError("Rework needs actionable corrections")


def _check_completion(task, evidence):
    """Refuse completion evidence that differs from the task's own verification and merge receipt."""
    verification, receipt = task["verification"], task.get("merge_receipt")
    verified = bool(verification) and verification["verdict"] == "pass"
    if evidence["task_id"] != task["id"] or not verified or evidence["accepted_commit"] != task["output_commit"]:
        raise ContractError("Current verification and accepted commit required")
    if not receipt or any(evidence[k] != receipt[k] for k in MERGE_FIELDS):
        raise ContractError("Independent provider confirmation of Codex review and merge required")


def _check_settlement(evidence):
    """Refuse settlement evidence that is not exactly the record a person must supply."""
    keys = {"task_id", "pr_url", "state", "actor", "head_sha", "reason"}
    if (not isinstance(evidence, dict) or set(evidence) != keys
            or not all(isinstance(v, str) and v for v in evidence.values())):
        raise ContractError("Settlement evidence needs exactly: " + ", ".join(sorted(keys)))
    if evidence["state"] not in ("merged", "closed") or not re.fullmatch(r"[0-9a-f]{40}", evidence["head_sha"]):
        raise ContractError("Settlement evidence needs state merged or closed and a full head commit")


def _confirms_settlement(facts, evidence):
    """True when GitHub shows the PR merged or closed by that person at that head."""
    if evidence["state"] == "merged":
        agrees = facts["merged"] and facts["merged_by"] == evidence["actor"]
    else:
        agrees = facts["state"] == "closed" and not facts["merged"] and facts["closed_by"] == evidence["actor"]
    return agrees and facts["head_sha"] == evidence["head_sha"]


def _publishable(task):
    """The output commit and task branch a PR may be opened for."""
    commit, branch = task["output_commit"], task["branch"] or ""
    if not commit:
        raise ContractError("No output commit to open a PR for")
    if not branch.startswith("task/") or task["issue"]["identifier"].lower() in branch.lower():
        # An issue ID in the branch name would let Linear auto-link and move the issue.
        raise ContractError("PR branch must be task/... without the issue identifier")
    return commit, branch


def _reusable_pull(app, branch, commit):
    """The branch's PR when it is open or already merged at the commit, or None when it has none."""
    pull = app.reads.pull_for_branch(branch)
    already_merged = bool(pull) and pull.merged and pull.head_sha == commit
    if pull and pull.state != "open" and not already_merged:
        raise ContractError("PR for task branch is closed; escalate instead of reopening")
    return pull


def _pull_body(task):
    issue = task["issue"]
    return ("Related to " + issue["identifier"] + "\n\nGoal: " + issue["goal"] + "\n\nAcceptance:\n"
            + "".join("- " + c + "\n" for c in issue["acceptance_criteria"]) + "\nTask: " + task["id"])


class _TaskMergeHooks:
    """Task state for the shared merge routine (merging.run)."""

    def __init__(self, manager, task, token, app):
        self.manager, self.token, self.app = manager, token, app
        self.task_id, self.commit = task["id"], task["output_commit"]
        self.number, self.base = task["pull_request"]["number"], github_app.base_branch(task["policy"])

    def _check_base(self, pull):
        if pull.base_ref != self.base:
            raise ContractError("PR target branch moved; verify again")

    def guard(self, pull):
        if pull.head_sha != self.commit:
            self.manager.observe_head(self.task_id, self.token, pull.head_sha)
            raise ContractError("PR head moved after verification; verify the new head")
        self._check_base(pull)

    @contextmanager
    def authorize(self):
        """Read the task and PR again inside the leased transaction that holds one provider write."""
        with self.manager._provider_write(self.task_id, self.token, "codex_merge", self.commit) as (db, current):
            _require_verified(current, self.commit)
            pull = self.app.reads.pull(self.number)
            if pull.head_sha != self.commit:
                raise _HeadMoved(pull.head_sha)
            self._check_base(pull)
            if self.app.reads.reviews(self.number).veto:
                raise ContractError("A human requested changes; escalate instead of merging")
            # Provider reads can outlast the lease even though the SQLite lock prevents takeover.
            self.manager.store.authorize(db)
            yield

    def intent(self, step):
        pass  # task writes are idempotent from GitHub state; no intent record

    def step(self, name, value):
        self.manager._merge_step(self.task_id, self.token, name, value)

    def stop(self, reason):
        self.manager._merge_step(self.task_id, self.token, "stopped", reason)

    def wait(self, reason):
        self.manager._merge_step(self.task_id, self.token, "waiting", reason)


class Manager:
    def __init__(self, database, registry, lease=None):
        from .turns import TurnLease
        self.store = Store(database)
        self.registry = registry
        self.lease = lease
        self.store.authorize = lambda db: TurnLease(self.store).require(db, self.lease)

    def task(self, task_id):
        with self.store.transaction(write=False) as db:
            return Store.task(db, task_id)

    def intake(self, issue):
        """Accept only current, fully fetched snapshots from the trusted intake adapter."""
        outcome = self._intake(issue)
        # Every outcome names its Linear issue, so a reconcile summary never shows an unnamed row.
        return {"issue": issue.get("identifier"), **outcome}

    def _intake(self, issue):
        repo = validate_registered_issue(self.registry, issue)
        if not repo:
            self.invalidate_issue(issue["issue_id"], "Project/repository no longer registered")
            return {"queued": False, "reason": "Unregistered project/repository"}
        issue_id, revision = issue["issue_id"], revision_of(issue)
        with self.store.transaction() as db:
            old = db.execute("SELECT data FROM snapshots WHERE issue=?", (issue_id,)).fetchone()
            if old and json.loads(old[0])["updated_at"] > issue["updated_at"]:
                return {"queued": False, "reason": "Stale snapshot"}
            db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?)", (issue_id, json.dumps(issue)))
            self._dependency(db, issue_id, issue["status"], issue["updated_at"])
            reason = self._hold_reason(db, issue)
            active = db.execute("SELECT data FROM tasks WHERE issue=? AND active=1", (issue_id,)).fetchone()
            if active:
                return self._refresh_task(db, json.loads(active[0]), issue, reason)
            existing = db.execute("SELECT id FROM tasks WHERE issue=? AND revision=?", (issue_id, revision)).fetchone()
            if existing:
                return {"queued": False, "task_id": existing[0], "reason": "Revision already accounted for"}
            if reason:
                # Closed issues are settled history: record why, but never comment on them.
                if issue["status"] == "open":
                    queue_comment(db, "triage:" + digest([_material(issue), reason]), issue["identifier"],
                                  "TRIAGE: " + reason)
                return {"queued": False, "reason": reason}
            return self._create_task(db, issue, repo)

    @staticmethod
    def _unmet(db, issue):
        """The issue's dependencies that are not known to be done, in the issue's order."""
        done = {row["issue"] for row in db.execute("SELECT issue FROM dependencies WHERE status='done'")}
        return [dep for dep in issue["dependencies"] if dep not in done]

    def _hold_reason(self, db, issue):
        """Why the issue cannot start now, or None."""
        if issue["status"] != "open":
            return ISSUE_CLOSED
        if issue["kind"] != "executable":
            return "Tracking parent"
        waiting = self._unmet(db, issue)
        return "Blocked dependencies: " + ", ".join(waiting) if waiting else None

    @staticmethod
    def _link_followup(db, task):
        """Link a follow-up issue's task to the escalated task it carries on, once."""
        if not task.get("followup_of"):
            linkage = followup.link(db, task["issue"]["issue_id"])
            if linkage:
                task["followup_of"] = linkage

    def _refresh_task(self, db, task, issue, reason):
        """Bring the active task up to a newer snapshot; a changed revision only marks it for replanning."""
        task["blocked"] = reason
        task["needs_replan"] = task["revision"] != revision_of(issue)
        if task["needs_replan"]:
            reason = "Material revision: settle current worker, then replan"
        else:
            task["issue"] = issue
        # A delayed draft ack can arrive after the follow-up task already exists.
        self._link_followup(db, task)
        Store.save(db, task)
        return {"queued": False, "task_id": task["id"], "reason": reason or "Existing execution"}

    def _create_task(self, db, issue, repo):
        """Create the task of a new revision, ready for planning."""
        issue_id, revision = issue["issue_id"], revision_of(issue)
        task_id = "task-" + digest([issue_id, revision])[:24]
        task = {"id": task_id, "issue": issue, "revision": revision, "phase": "planning", "plan_revision": 0,
                "attempt": 0, "policy": copy.deepcopy(repo), "policy_digest": digest(repo), "context": None,
                "output_commit": None, "verification": None, "needs_replan": False, "blocked": None,
                "workspace": None, "branch": None}
        self._link_followup(db, task)
        db.execute("INSERT INTO tasks VALUES(?,?,?,?,?)", (task_id, issue_id, revision, 1, json.dumps(task)))
        queue_comment(db, task_id + ":triage", issue["identifier"], "TRIAGE: eligible; Claude planning. " + task_id)
        return {"queued": True, "task_id": task_id}

    @staticmethod
    def _dependency(db, issue_id, status, updated_at):
        if status not in ("open", "done", "canceled"):
            raise ContractError("Unknown dependency status")
        # Newer-or-equal provider timestamps win; an older read never overwrites.
        db.execute("INSERT INTO dependencies VALUES(?,?,?) ON CONFLICT(issue) DO UPDATE"
                   " SET status=excluded.status, updated_at=excluded.updated_at"
                   " WHERE excluded.updated_at >= dependencies.updated_at", (issue_id, status, updated_at))

    def dependency(self, issue_id, status, updated_at):
        with self.store.transaction() as db:
            self._dependency(db, issue_id, status, updated_at)

    def invalidate_issue(self, issue_id, reason):
        with self.store.transaction() as db:
            db.execute("DELETE FROM snapshots WHERE issue=?", (issue_id,))
            rows = db.execute("SELECT data FROM tasks WHERE issue=? AND active=1", (issue_id,)).fetchall()
            for row in rows:
                task = json.loads(row[0])
                task["blocked"] = reason
                task["needs_replan"] = True
                Store.save(db, task)

    def reconsider(self, exclude=()):
        with self.store.transaction(write=False) as db:
            snapshots = [json.loads(r[0]) for r in db.execute("SELECT data FROM snapshots ORDER BY issue")]
        return [self.intake(s) for s in snapshots if s["issue_id"] not in exclude]

    def claim(self, task_id, owner, workspace, branch):
        workspace = os.path.normcase(str(Path(workspace).resolve()))
        with self.store.transaction() as db:
            task = Store.task(db, task_id)
            current = db.execute("SELECT * FROM ownership WHERE task=?", (task_id,)).fetchone()
            same = bool(current) and (current["owner"], current["workspace"]) == (owner, workspace)
            if task["phase"] in phases.SETTLED:
                # The same owner may recover the token of a done follow-up whose PR closure is pending.
                if same and followup.closure_pending(db, task):
                    return current["token"]
                raise ContractError("Task is settled")
            if same:
                return current["token"]
            if current:
                raise ContractError("Existing owner must be recovered; never steal on timeout")
            token = str(uuid.uuid4())
            try:
                db.execute("INSERT INTO ownership VALUES(?,?,?,?)", (workspace, task_id, token, owner))
            except Exception as exc:
                raise ContractError("Workspace already has a writer") from exc
            task.update(workspace=workspace, branch=branch)
            Store.save(db, task)
            return token

    def _owned(self, db, task_id, token, operation, allow_blocked=False):
        row = db.execute("SELECT * FROM ownership WHERE task=? AND token=?", (task_id, token)).fetchone()
        if not row:
            raise ContractError("Stale or absent ownership token")
        task = Store.task(db, task_id)
        phases.check(operation, task["phase"])
        if not allow_blocked:
            if self._unmet(db, task["issue"]):
                raise ContractError("Dependency no longer permits execution")
            if task["needs_replan"] or task["blocked"]:
                raise ContractError("Task is blocked or requires replanning")
        return task

    def pin_context(self, task_id, token, reference):
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "pin_context")
            repo = task["policy"]
            if reference["source_commit"] not in self.registry["reviewed_master_commits"]:
                raise ContractError("Unreviewed master commit")
            context.load(reference, repo["required_context"])
            if task["context"] and task["context"] != reference:
                raise ContractError("Retries retain original context")
            task["context"] = reference
            Store.save(db, task)

    def record_plan(self, task_id, token, plan):
        validate("plan", plan)
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "record_plan")
            self._binding(task, plan)
            repo = task["policy"]
            context.load(task["context"], repo["required_context"])
            required = set(repo["required_context"] + repo["documentation_entrypoints"])
            if not required.issubset(plan["read_documents"]) or not plan["latest_handoff_read"]:
                raise ContractError("Plan must explicitly load required guidance, local instructions and HANDOFF")
            if plan["revision"] != task["plan_revision"] + 1:
                raise ContractError("Plan revision mismatch")
            for library, version in repo.get("dependency_versions", {}).items():
                sources = plan["documentation_sources"]
                if not any(d["library_id"] == library and d["version"] == version for d in sources):
                    raise ContractError("Context7 documentation for installed dependency version is required")
            task.update(plan=plan, plan_revision=plan["revision"])
            phases.advance(task, "ready")
            Store.save(db, task)
            queue_comment(db, task_id + ":plan:" + str(plan["revision"]), task["issue"]["identifier"],
                    "PLAN\n" + json.dumps(plan, indent=2))

    @staticmethod
    def _binding(task, report):
        context_ref = task["context"]
        if report["task_id"] != task["id"] or not context_ref or report["context_digest"] != context_ref["digest"]:
            raise ContractError("Report identity/context mismatch")
        if "plan_revision" in report and report["plan_revision"] != task["plan_revision"]:
            raise ContractError("Report plan mismatch")

    def prepare_dispatch(self, task_id, token, runner, live=False):
        validate("runner", runner)
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "prepare_dispatch")
            repo = task["policy"]
            _check_runner(repo, runner)
            gates_open = self._live_gates_open(repo, runner)  # read for a simulation too: a broken registry stops it
            if live and not gates_open:
                raise ContractError("Live activation gates are not satisfied")
            context.load(task["context"], repo["required_context"])
            if task["phase"] == "implementing":
                # Only a live dispatch replaces a simulated one that never reached Orca; the attempt is kept.
                self._replaceable_simulation(task, live)
                task.setdefault("replaced_simulated_requests", []).append(task["dispatch_request_id"])
            else:
                if task["attempt"] >= MAX_ATTEMPTS:
                    raise ContractError("Implementation attempt limit reached")
                task["attempt"] += 1
                phases.advance(task, "implementing")
            task["dispatch_mode"] = "live" if live else "simulated"
            task["dispatch_request_id"] = str(uuid.uuid4())
            Store.save(db, task)
            return self.envelope(task)

    def _live_gates_open(self, repo, runner):
        return (self.registry["automation_enabled"] and runner["enabled"] and runner["mode"] == "live"
                and repo["merge_gate_audited"] and bool(repo.get("merge_identity")))

    @staticmethod
    def _replaceable_simulation(task, live):
        if not live:
            raise ContractError("Only a live dispatch may replace the current dispatch")
        if task.get("dispatch_mode") != "simulated":
            raise ContractError("Only a simulated dispatch may be replaced")
        if task.get("orca_receipts"):
            raise ContractError("Dispatch has an Orca receipt; recover it instead of replacing it")
        if task.get("output_commit"):
            raise ContractError("Dispatch already has an output commit")

    @staticmethod
    def envelope(task):
        issue, checks = task["issue"], task["policy"]["checks"]
        result = {"version": "1.0", "task_id": task["id"], "issue_id": issue["issue_id"],
                  "repo_id": issue["repo_id"], "base_commit": issue["base_commit"],
                  "phase": task["phase"], "plan_revision": task["plan_revision"], "context": task["context"],
                  "allowed_scope": issue["allowed_scope"], "acceptance_criteria": issue["acceptance_criteria"],
                  "required_checks": issue["required_checks"], "plan": task["plan"], "attempt": task["attempt"],
                  "corrections": [normalize_finding(finding)
                                  for finding in (task.get("verification") or {}).get("corrections", [])],
                  "execution_policy_digest": task["policy_digest"],
                  "check_commands": [{"id": check_id, "argv": checks[check_id]["argv"],
                                      "timeout_seconds": checks[check_id].get("timeout_seconds", 120)}
                                     for check_id in issue["required_checks"]]}
        return validate("task", result)

    @staticmethod
    def _checks(task, checks, commit):
        """The report must cover exactly the required checks at this commit; failed ones are allowed."""
        ids = [c["id"] for c in checks]
        if len(ids) != len(set(ids)) or set(ids) != set(task["issue"]["required_checks"]):
            raise ContractError("Required check set differs")
        if any(c["commit"] != commit for c in checks):
            raise ContractError("Checks must pass against exact recorded commit")

    def implementation(self, task_id, token, result):
        validate("implementation-result", result)
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "implementation")
            self._binding(task, result)
            if result["attempt"] != task["attempt"]:
                raise ContractError("Stale implementation attempt")
            for path in result["changed_files"]:
                if not within(path, task["issue"]["allowed_scope"]):
                    raise ContractError("Reported changes exceed allowed scope")
            self._checks(task, result["tests"], result["output_commit"])
            task.update(implementation=result, output_commit=result["output_commit"], verification=None)
            phases.advance(task, "verifying")
            Store.save(db, task)
            if all(c["passed"] for c in result["tests"]):
                queue_status(db, task_id + ":review:" + result["output_commit"], task["issue"]["identifier"],
                             "In Review")

    @staticmethod
    def _same_findings(recorded, verifier):
        """The record may re-rate findings upward but may not reword, add or drop one."""
        def counts(findings, blocking_only=False):
            result = {}
            for finding in findings:
                if blocking_only and finding_severity(finding) != "blocking":
                    continue
                text = finding_text(finding)
                result[text] = result.get(text, 0) + 1
            return result

        if counts(recorded) != counts(verifier):
            raise ContractError("Recorded findings differ from the verifier output")
        recorded_blocking, verifier_blocking = counts(recorded, True), counts(verifier, True)
        for text, count in verifier_blocking.items():
            if recorded_blocking.get(text, 0) < count:
                raise ContractError("A recorded verdict cannot lower a blocking finding")

    def _check_verifier_output(self, result, verifier_output):
        """The recorded result must be the verifier's own, for the same task, commit, plan and context."""
        for field in ("task_id", "reviewed_commit", "plan_revision", "context_digest"):
            if verifier_output[field] != result[field]:
                raise ContractError("Verifier output is for a different verification")
        self._same_findings(result["corrections"], verifier_output["corrections"])

    def verify(self, task_id, token, result, verifier_output=None):
        validate("verification-result", result)
        if verifier_output is not None:
            validate("verification-result", verifier_output)
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "verify")
            self._binding(task, result)
            if result["reviewed_commit"] != task["output_commit"]:
                raise ContractError("Verification commit is stale")
            self._checks(task, result["checks"], result["reviewed_commit"])
            criteria = [e["criterion"] for e in result["acceptance_evidence"]]
            if len(criteria) != len(set(criteria)) or set(criteria) != set(task["issue"]["acceptance_criteria"]):
                raise ContractError("Every acceptance criterion needs independent evidence")
            if verifier_output is not None:
                self._check_verifier_output(result, verifier_output)
            _check_verdict(result)
            task["verification"] = result
            if result["verdict"] == "pass":
                phases.advance(task, "awaiting_review")
            else:
                phases.advance(task, "rework" if task["attempt"] < MAX_ATTEMPTS else "escalated")
            Store.save(db, task)
            queue_comment(db, task_id + ":verification:" + digest(result), task["issue"]["identifier"],
                    "VERIFICATION\n" + json.dumps(result, indent=2) + "\nNext phase: " + task["phase"])

    def observe_head(self, task_id, token, commit):
        if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
            raise ContractError("Expected full commit")
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "observe_head")
            if task["output_commit"] != commit:
                task.update(output_commit=commit, verification=None, merge_receipt=None, merge_steps={})
                phases.advance(task, "verifying")
                Store.save(db, task)

    def open_pr(self, task_id, token, app):
        """Push the output commit to the task branch and open (or reuse) its PR as the PR-opening App."""
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "open_pr")
        commit, branch = _publishable(task)
        pull = _reusable_pull(app, branch, commit)
        if not pull or pull.head_sha != commit:
            with self._provider_write(task_id, token, "open_pr", commit):
                app.push(task["workspace"], commit, branch)
        if pull:
            number = pull.number
        else:
            with self._provider_write(task_id, token, "open_pr", commit):
                number = app.open_pull(branch, github_app.base_branch(task["policy"]), task["issue"]["goal"],
                                       _pull_body(task))["number"]
        pull = app.reads.pull(number)
        if pull.head_sha != commit:
            raise ContractError("PR head differs from output commit")
        record = {"number": pull.number, "url": pull.url, "opened_by": pull.author.login, "commit": commit}
        with self.store.transaction() as db:
            current = self._owned(db, task_id, token, "open_pr")
            if current["output_commit"] != commit:
                raise ContractError("Output commit changed while opening the PR")
            current["pull_request"] = record
            Store.save(db, current)
        return record

    def _merge_step(self, task_id, token, step, value):
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "codex_merge", allow_blocked=True)
            steps = task.setdefault("merge_steps", {})
            steps[step] = value
            if step == "merged":
                steps.pop("stopped", None)  # an earlier stop or wait was resolved before this merge
                steps.pop("waiting", None)
            Store.save(db, task)

    @contextmanager
    def _provider_write(self, task_id, token, operation, commit):
        # Keep invalidation and turn takeover outside the authorization/write interval.
        try:
            with self.store.transaction() as db:
                task = self._owned(db, task_id, token, operation)
                if task["output_commit"] != commit:
                    raise ContractError("Output commit changed before provider write")
                yield db, task
        except _HeadMoved as exc:
            # The failed provider authorization transaction has rolled back and released its lock.
            self.observe_head(task_id, token, exc.commit)
            raise ContractError(str(exc)) from None

    def codex_merge(self, task_id, token, app, get, clock=time.monotonic, sleep=time.sleep):
        """Codex checks, approves and merges the exact verified commit, then the read-only gate confirms it.

        Returns the provider receipt, or {"waiting": True, "reason": ...} when checks had not
        settled; the next coordinator turn reruns it.
        """
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "codex_merge")
        verification, pull_request = task["verification"], task.get("pull_request")
        commit = task["output_commit"]
        _require_verified(task, commit)
        if not pull_request:
            raise ContractError("Open the PR before merging")
        author = verification["author"]
        summary = author.capitalize() + " verified " + commit + " for " + task_id + ". " + verification["diff_evidence"]
        hooks = _TaskMergeHooks(self, task, token, app)
        result = merging.run(app, github.RepoReads(task["policy"]["url"], get), hooks, number=pull_request["number"],
                             head=commit, identity=task["policy"].get("merge_identity"), author=author,
                             summary=summary, clock=clock, sleep=sleep)
        if result["outcome"] == "waiting":
            return {"waiting": True, "reason": result["reason"]}
        self._merge_step(task_id, token, "merged", commit)
        return self.confirm_merge(task_id, token, get, pull_request["url"])

    def confirm_merge(self, task_id, token, get, pr_url):
        # The read adapter is selected by trusted coordinator configuration, never by issue/worker output.
        task = self.task(task_id)
        repo = task["policy"]
        if not repo.get("merge_identity"):
            raise ContractError("Codex merge identity is not configured for this repository")
        receipt = github.confirm(github.RepoReads(repo["url"], get), pr_url, task["output_commit"],
                                 repo["merge_identity"])
        required = set(MERGE_FIELDS) | {"evidence"}
        if set(receipt) != required or not all(isinstance(v, str) and v for v in receipt.values()):
            raise ContractError("Provider merge receipt is incomplete")
        with self.store.transaction() as db:
            current = self._owned(db, task_id, token, "confirm_merge")
            if receipt["accepted_commit"] != current["output_commit"]:
                raise ContractError("Provider head differs from currently verified commit")
            current["merge_receipt"] = receipt
            Store.save(db, current)
        return receipt

    def complete(self, task_id, token, evidence, trees=None, ancestry=None):
        """Final acceptance. `trees` and `ancestry` come from the CLI's own Git reads, never from the evidence file."""
        validate("completion", evidence)
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "complete")
            followup.require_ancestry(task, ancestry)
            _check_completion(task, evidence)
            reused = evidence_checks.merged_checks(evidence, task["issue"]["required_checks"],
                                                   task["verification"]["checks"], trees)
            completion = dict(evidence, checks_reused=reused) if reused else evidence
            task.update(completion=completion)
            phases.advance(task, "done")
            Store.save(db, task)
            identifier = task["issue"]["identifier"]
            queue_comment(db, task_id + ":completion", identifier, "COMPLETION\n" + json.dumps(completion, indent=2))
            queue_status(db, task_id + ":done", identifier, "Done")
            closure = followup.close_on_complete(db, task, evidence, ancestry)
            if closure is None:
                return None
            task["followup_closure"] = closure
            Store.save(db, task)
            return {"followup_closure": closure}

    def draft_followup(self, task_id, token, draft):
        """Enqueue exactly one narrowed follow-up draft for an escalated task; send nothing."""
        validate("followup-draft", draft)
        with self.store.transaction() as db:
            task = Store.task(db, task_id)
            if task["phase"] != "escalated":
                raise ContractError("Only an escalated task can get a follow-up draft (phase: "
                                    + task["phase"] + ")")
            task = self._owned(db, task_id, token, "draft_followup")
            return followup.draft(db, self.registry, task, draft)

    def close_escalated_pr(self, task_id, token, app):
        """Close the escalated task's PR as the App that opened it, once its follow-up completed."""
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "close_escalated_pr")
            target = followup.prepare_pr_close(db, task)
        return followup.close_escalated_pr(self.store, target, app)

    def release(self, task_id, token, settlement_evidence):
        if not settlement_evidence:
            raise ContractError("Positive Orca settlement evidence required")
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "release", allow_blocked=True)
            task["release_evidence"] = settlement_evidence
            Store.save(db, task)
            db.execute("DELETE FROM ownership WHERE task=?", (task_id,))

    def record_orca_receipt(self, task_id, token, receipt):
        """Preserve runtime authority and exact recovery action; timeout never releases ownership."""
        required = {"run_id", "orca_task_id", "dispatch_id", "request_id", "status", "recovery"}
        if set(receipt) != required or not all(isinstance(v, str) and v for v in receipt.values()):
            raise ContractError("Incomplete Orca authority receipt")
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "record_orca_receipt", allow_blocked=True)
            if receipt["request_id"] != task.get("dispatch_request_id"):
                raise ContractError("Orca receipt request differs from prepared attempt")
            task.setdefault("orca_receipts", []).append(receipt)
            Store.save(db, task)

    def supersede(self, task_id, token, settlement_evidence):
        """Called only after Orca has positively settled the old authoritative Dispatch."""
        if not settlement_evidence:
            raise ContractError("Settlement evidence required")
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "supersede", allow_blocked=True)
            if not task["needs_replan"]:
                raise ContractError("No material revision pending")
            snapshot = db.execute("SELECT data FROM snapshots WHERE issue=?",
                                  (task["issue"]["issue_id"],)).fetchone()
            if not snapshot:
                raise ContractError("Clarify incomplete issue before superseding its preserved identity")
            current = json.loads(snapshot[0])
            revision = revision_of(current)
            if revision == task["revision"]:
                raise ContractError("Unchanged revision must resume its existing identity")
            task.update(settlement_evidence=settlement_evidence)
            phases.advance(task, "superseded")
            Store.save(db, task)
            db.execute("DELETE FROM ownership WHERE task=?", (task_id,))
        return self.reconsider()

    def settle_external(self, task_id, token, evidence, get):
        """Settle a task whose work a person merged or closed outside the manager, never as Done."""
        _check_settlement(evidence)
        with self.store.transaction(write=False) as db:
            task = self._settleable(db, task_id, token, evidence)
        reads = github.RepoReads(task["policy"]["url"], get)
        facts = reads.pull_facts(github.pr_number(reads.url, evidence["pr_url"]))
        if not _confirms_settlement(facts, evidence):
            raise ContractError("GitHub does not confirm the settlement evidence")
        record = {"evidence": evidence, "github": facts}
        with self.store.transaction() as db:
            task = self._settleable(db, task_id, token, evidence)
            task["external_settlement"] = record
            phases.advance(task, "superseded")
            Store.save(db, task)
            db.execute("DELETE FROM ownership WHERE task=?", (task_id,))
            queue_comment(db, task_id + ":external", task["issue"]["identifier"],
                          "SETTLED OUTSIDE CONTRACT MASTER\n" + json.dumps(record, indent=2))
        return record

    def _settleable(self, db, task_id, token, evidence):
        task = self._owned(db, task_id, token, "settle_external", allow_blocked=True)
        if evidence["task_id"] != task_id:
            raise ContractError("Settlement evidence names another task")
        if task["blocked"] != ISSUE_CLOSED:
            raise ContractError("Only a task whose issue is closed can settle outside the manager")
        try:
            github.pr_number(task["policy"]["url"], evidence["pr_url"])
        except ContractError:
            raise ContractError("PR must belong to the registered repository") from None
        own = (task.get("pull_request") or {}).get("url")
        if own and own != evidence["pr_url"]:
            raise ContractError("Settlement evidence must name the task's own PR")
        return task

    def handoff(self, task_id, token, report):
        validate("handoff", report)
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "handoff", allow_blocked=True)
            workspace = os.path.normcase(str(Path(report["workspace"]).resolve()))
            describes_task = (report["task_id"] == task_id and report["phase"] == task["phase"]
                              and workspace == task["workspace"] and report["branch"] == task["branch"])
            if not describes_task:
                raise ContractError("HANDOFF does not describe authoritative task")
            owner = db.execute("SELECT owner FROM ownership WHERE task=?", (task_id,)).fetchone()[0]
            if report["owner"] != owner:
                raise ContractError("HANDOFF owner mismatch")
            db.execute("INSERT OR REPLACE INTO handoffs VALUES(?,?)", (task_id, json.dumps(report)))
            queue_comment(db, task_id + ":handoff:" + digest(report), task["issue"]["identifier"],
                    "HANDOFF\n" + json.dumps(report, indent=2))
        self.export_handoffs()

    def export_handoffs(self):
        directory = self.store.path.parent / "handoffs"
        # Serialize snapshot reading and file publication with handoff updates and other exports.
        with self.store.transaction() as db:
            directory.mkdir(exist_ok=True)
            for row in db.execute("SELECT task,data FROM handoffs"):
                path = directory / (row["task"] + ".json")
                temp = path.with_suffix(".tmp")
                temp.write_text(row["data"] + "\n")
                temp.replace(path)
