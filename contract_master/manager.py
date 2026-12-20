"""Trusted coordinator API. Worker reports are data, never execution authority."""
import copy
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from . import context, evidence as evidence_checks, github, github_app, merging, phases
from .contracts import ContractError, digest, safe_path, validate, within
from .store import Store

# Fields whose change makes a new task revision. Comments, labels and status do not.
MATERIAL_FIELDS = ("issue_id", "repo_id", "base_commit", "goal", "allowed_scope", "acceptance_criteria",
                   "required_checks")


LABEL_PREFIX = "repo:"
# Claude adds this to every issue it writes; a person removing it is the approval.
APPROVAL_LABEL = "needs-approval"
MANUAL_LABEL = "manual"
OPS_LABEL = "type:ops"


def route(registry, issue):
    """Check the issue's repository label against the block's repo_id.

    Labels never choose a repository on their own: a missing, unknown or conflicting
    label, or one that names another repository, needs clarification before dispatch.
    """
    labels = issue.get("repo_labels", [])
    owners = {p["linear_label"]: r for r, p in registry["repositories"].items() if p.get("linear_label")}
    expected = registry["repositories"][issue["repo_id"]].get("linear_label")
    if len(labels) > 1:
        raise ContractError("Conflicting repository labels: " + ", ".join(labels))
    if labels:
        label = labels[0]
        if label not in owners:
            raise ContractError("Repository label " + label + " is not registered")
        if owners[label] != issue["repo_id"]:
            raise ContractError("Repository label " + label + " routes to " + owners[label]
                                + ", but the automation block names " + issue["repo_id"])
    elif expected:
        raise ContractError("Missing repository label " + expected + " for " + issue["repo_id"])


def revision_of(issue):
    return digest({k: issue[k] for k in MATERIAL_FIELDS})


REQUIRED_CAPABILITIES = {"read_files", "edit_files", "execute_commands", "git", "structured_results"}
MERGE_FIELDS = ("accepted_commit", "merged_commit", "reviewer", "merger", "pr_url")

# An advisory finding that mentions one of these still blocks: the verifier or the
# coordinator may have under-rated a security, secret-handling, permission, file-mode
# or sandbox finding, and recording must never wave those through.
BLOCKING_WORDS = ("secret", "token", "credential", "password", "permission", "chmod", "0777",
                  "world-writable", "sandbox", "injection", "no_log")


def finding_text(finding):
    """A finding's text; a plain string stands for itself (it is always a correction)."""
    return finding if isinstance(finding, str) else finding["text"]


def finding_severity(finding):
    """A finding's severity; a legacy plain string counts as blocking."""
    return "blocking" if isinstance(finding, str) else finding["severity"]


def is_correction(finding):
    """True for anything that must cause rework: strings, blocking, or security advisories."""
    if finding_severity(finding) == "blocking":
        return True
    text = finding_text(finding).lower()
    return any(word in text for word in BLOCKING_WORDS)


def normalize_finding(finding):
    """The envelope form of a finding: an object whose severity the classifier cannot lower."""
    severity = "blocking" if is_correction(finding) else "advisory"
    return {"text": finding_text(finding), "severity": severity}


def queue_comment(db, key, identifier, body):
    Store.enqueue(db, key, identifier, {"kind": "comment", "body": body})


def queue_status(db, key, identifier, state):
    Store.enqueue(db, key, identifier, {"kind": "status", "state": state})


def validate_registered_issue(registry, issue):
    """Verify an executable issue snapshot against registered repository scope and checks."""
    validate("issue", issue)
    repo = registry["repositories"].get(issue["repo_id"])
    if not repo or issue["project_id"] not in repo["linear_projects"]:
        return None
    route(registry, issue)
    if issue["base_commit"] == "0" * 40:
        raise ContractError("Placeholder base commit is not executable")
    for path in issue["allowed_scope"]:
        safe_path(path)
        if not within(path, repo["allowed_scope"]):
            raise ContractError("Issue cannot expand registered scope")
    if not set(issue["required_checks"]).issubset(repo["checks"]):
        raise ContractError("Issue cannot introduce commands")
    return repo


class _HeadMoved(ContractError):
    def __init__(self, commit):
        self.commit = commit
        super().__init__("PR head moved; verify the new head")



class _TaskMergeHooks:
    """Task state for the shared merge routine (merging.run)."""

    def __init__(self, manager, task_id, token, app, number, commit, policy):
        self.manager, self.task_id, self.token = manager, task_id, token
        self.app, self.number, self.commit, self.policy = app, number, commit, policy

    def guard(self, pull):
        if pull["head"]["sha"] != self.commit:
            self.manager.observe_head(self.task_id, self.token, pull["head"]["sha"])
            raise ContractError("PR head moved after verification; verify the new head")
        if (pull.get("base") or {}).get("ref") != github_app.base_branch(self.policy):
            raise ContractError("PR target branch moved; verify again")

    @contextmanager
    def authorize(self):
        with self.manager._provider_write(self.task_id, self.token, "codex_merge", self.commit) as (db, current):
            self.manager._authorize_merge(db, current, self.app, self.number, self.commit)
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
        material = {k: issue[k] for k in MATERIAL_FIELDS}
        revision = digest(material)
        task_id = "task-" + digest([issue["issue_id"], revision])[:24]
        with self.store.transaction() as db:
            old = db.execute("SELECT data FROM snapshots WHERE issue=?", (issue["issue_id"],)).fetchone()
            if old and json.loads(old[0])["updated_at"] > issue["updated_at"]:
                return {"queued": False, "reason": "Stale snapshot"}
            db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?)", (issue["issue_id"], json.dumps(issue)))
            self._dependency(db, issue["issue_id"], issue["status"], issue["updated_at"])
            waiting = []
            for dep in issue["dependencies"]:
                row = db.execute("SELECT status FROM dependencies WHERE issue=?", (dep,)).fetchone()
                if not row or row[0] != "done":
                    waiting.append(dep)
            reason = None
            if issue["status"] != "open":
                reason = "Issue is closed"
            elif issue["kind"] != "executable":
                reason = "Tracking parent"
            elif waiting:
                reason = "Blocked dependencies: " + ", ".join(waiting)
            active = db.execute("SELECT data FROM tasks WHERE issue=? AND active=1", (issue["issue_id"],)).fetchone()
            if active:
                task = json.loads(active[0])
                task["blocked"] = reason
                if task["revision"] == revision:
                    task["issue"] = issue
                    task["needs_replan"] = False
                else:
                    task["needs_replan"] = True
                    reason = "Material revision: settle current worker, then replan"
                if not task.get("followup_of"):
                    # A delayed draft ack can arrive after the follow-up task already exists.
                    linkage = self._link_followup(db, issue["issue_id"])
                    if linkage:
                        task["followup_of"] = linkage
                Store.save(db, task)
                return {"queued": False, "task_id": task["id"], "reason": reason or "Existing execution"}
            existing = db.execute("SELECT id FROM tasks WHERE issue=? AND revision=?",
                                  (issue["issue_id"], revision)).fetchone()
            if existing:
                return {"queued": False, "task_id": existing[0], "reason": "Revision already accounted for"}
            if reason:
                # Closed issues are settled history: record why, but never comment on them.
                if issue["status"] == "open":
                    queue_comment(db, "triage:" + digest([material, reason]), issue["identifier"], "TRIAGE: " + reason)
                return {"queued": False, "reason": reason}
            task = {"id": task_id, "issue": issue, "revision": revision, "phase": "planning", "plan_revision": 0,
                    "attempt": 0, "policy": copy.deepcopy(repo), "policy_digest": digest(repo), "context": None,
                    "output_commit": None, "verification": None, "needs_replan": False, "blocked": None,
                    "workspace": None, "branch": None}
            linkage = self._link_followup(db, issue["issue_id"])
            if linkage:
                task["followup_of"] = linkage
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?)",
                       (task_id, issue["issue_id"], revision, 1, json.dumps(task)))
            queue_comment(db, task_id + ":triage", issue["identifier"], "TRIAGE: eligible; Claude planning. " + task_id)
            return {"queued": True, "task_id": task_id}

    @staticmethod
    def _link_followup(db, issue_id):
        """The link for this issue: its recorded association, else a matching delivered draft receipt."""
        found = db.execute("SELECT issue, task FROM followups WHERE followup_issue=?", (issue_id,)).fetchone()
        if found:
            return {"task": found["task"], "issue": found["issue"]}
        rows = db.execute("SELECT f.issue, f.task, o.receipt FROM followups f"
                          " JOIN outbox o ON o.key=f.draft_key"
                          " WHERE f.followup_issue IS NULL AND o.status='delivered' ORDER BY f.rowid")
        for row in rows:
            try:
                receipt = json.loads(row["receipt"])
            except (TypeError, ValueError):
                continue  # Not an ack we can read: it matches nothing.
            if isinstance(receipt, dict) and receipt.get("issue_id") == issue_id:
                db.execute("UPDATE followups SET followup_issue=? WHERE issue=?", (issue_id, row["issue"]))
                return {"task": row["task"], "issue": row["issue"]}
        return None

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
            if task["phase"] in phases.SETTLED:
                # The same owner may recover the token of a done follow-up whose PR closure is pending.
                if (current and current["owner"] == owner and current["workspace"] == workspace
                        and self._closure_pending(db, task)):
                    return current["token"]
                raise ContractError("Task is settled")
            if current:
                if current["owner"] == owner and current["workspace"] == workspace:
                    return current["token"]
                raise ContractError("Existing owner must be recovered; never steal on timeout")
            token = str(uuid.uuid4())
            try:
                db.execute("INSERT INTO ownership VALUES(?,?,?,?)", (workspace, task_id, token, owner))
            except Exception as exc:
                raise ContractError("Workspace already has a writer") from exc
            task.update(workspace=workspace, branch=branch)
            Store.save(db, task)
            return token

    @staticmethod
    def _closure_pending(db, task):
        if task["phase"] != "done" or not (task.get("followup_closure") or {}).get("closed"):
            return False
        escalated = Store.task(db, task["followup_of"]["task"])
        record = escalated.get("followup_completion") or {}
        # A hand-off to a person stays recoverable too, so its handoff and release can still run.
        return record.get("followup_task") == task["id"] and record.get("pr_closed") is not True

    def _owned(self, db, task_id, token, operation, allow_blocked=False):
        row = db.execute("SELECT * FROM ownership WHERE task=? AND token=?", (task_id, token)).fetchone()
        if not row:
            raise ContractError("Stale or absent ownership token")
        task = Store.task(db, task_id)
        phases.check(operation, task["phase"])
        if not allow_blocked:
            for dep in task["issue"]["dependencies"]:
                status = db.execute("SELECT status FROM dependencies WHERE issue=?", (dep,)).fetchone()
                if not status or status[0] != "done":
                    raise ContractError("Dependency no longer permits execution")
        if not allow_blocked and (task["needs_replan"] or task["blocked"]):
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
            if runner["role"] != "deepseek" or not REQUIRED_CAPABILITIES.issubset(runner["capabilities"]):
                raise ContractError("Unsupported implementation runner capabilities")
            if runner["id"] != repo["implementation_runner"]:
                raise ContractError("Runner is not registered for this repository")
            gates_open = (self.registry["automation_enabled"] and runner["enabled"] and runner["mode"] == "live"
                          and repo["merge_gate_audited"] and bool(repo.get("merge_identity")))
            if live and not gates_open:
                raise ContractError("Live activation gates are not satisfied")
            context.load(task["context"], repo["required_context"])
            if task["phase"] == "implementing":
                # Only a live dispatch replaces a simulated one that never reached Orca; the attempt is kept.
                self._replaceable_simulation(task, live)
                task.setdefault("replaced_simulated_requests", []).append(task["dispatch_request_id"])
            else:
                if task["attempt"] >= 2:
                    raise ContractError("Implementation attempt limit reached")
                task["attempt"] += 1
                phases.advance(task, "implementing")
            task["dispatch_mode"] = "live" if live else "simulated"
            task["dispatch_request_id"] = str(uuid.uuid4())
            Store.save(db, task)
            return self.envelope(task)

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
    def _checks(task, checks, commit, require_pass=True):
        ids = [c["id"] for c in checks]
        if len(ids) != len(set(ids)) or set(ids) != set(task["issue"]["required_checks"]):
            raise ContractError("Required check set differs")
        if any(c["commit"] != commit or (require_pass and not c["passed"]) for c in checks):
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
            self._checks(task, result["tests"], result["output_commit"], require_pass=False)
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

    def verify(self, task_id, token, result, verifier_output=None):
        validate("verification-result", result)
        if verifier_output is not None:
            validate("verification-result", verifier_output)
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "verify")
            self._binding(task, result)
            if result["reviewed_commit"] != task["output_commit"]:
                raise ContractError("Verification commit is stale")
            self._checks(task, result["checks"], result["reviewed_commit"], require_pass=False)
            evidence = result["acceptance_evidence"]
            criteria = [e["criterion"] for e in evidence]
            if len(criteria) != len(set(criteria)) or set(criteria) != set(task["issue"]["acceptance_criteria"]):
                raise ContractError("Every acceptance criterion needs independent evidence")
            if verifier_output is not None:
                for field in ("task_id", "reviewed_commit", "plan_revision", "context_digest"):
                    if verifier_output[field] != result[field]:
                        raise ContractError("Verifier output is for a different verification")
                self._same_findings(result["corrections"], verifier_output["corrections"])
            corrections = [finding for finding in result["corrections"] if is_correction(finding)]
            advisory = [finding for finding in result["corrections"] if not is_correction(finding)]
            passed = all(e["passed"] for e in evidence) and all(c["passed"] for c in result["checks"])
            if result["verdict"] == "pass":
                if not passed or corrections:
                    raise ContractError("Passing verdict conflicts with evidence")
            elif not corrections:
                if passed and advisory:
                    raise ContractError("Advisory findings do not need rework")
                raise ContractError("Rework needs actionable corrections")
            task["verification"] = result
            if result["verdict"] == "pass":
                phases.advance(task, "awaiting_review")
            else:
                phases.advance(task, "rework" if task["attempt"] < 2 else "escalated")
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
        commit, branch, issue = task["output_commit"], task["branch"] or "", task["issue"]
        if not commit:
            raise ContractError("No output commit to open a PR for")
        if not branch.startswith("task/") or issue["identifier"].lower() in branch.lower():
            # An issue ID in the branch name would let Linear auto-link and move the issue.
            raise ContractError("PR branch must be task/... without the issue identifier")
        pull = app.find_pull(branch)
        # The list endpoint reports merged_at, the single-PR endpoint merged.
        merged = bool(pull) and bool(pull.get("merged") or pull.get("merged_at"))
        already_merged = merged and pull["head"]["sha"] == commit
        if pull and pull["state"] != "open" and not already_merged:
            raise ContractError("PR for task branch is closed; escalate instead of reopening")
        if not pull or pull["head"]["sha"] != commit:
            with self._provider_write(task_id, token, "open_pr", commit):
                app.push(task["workspace"], commit, branch)
        if not pull:
            body = ("Related to " + issue["identifier"] + "\n\nGoal: " + issue["goal"] + "\n\nAcceptance:\n"
                    + "".join("- " + c + "\n" for c in issue["acceptance_criteria"]) + "\nTask: " + task_id)
            with self._provider_write(task_id, token, "open_pr", commit):
                pull = app.open_pull(branch, github_app.base_branch(task["policy"]), issue["goal"], body)
        pull = app.pull(pull["number"])
        if pull["head"]["sha"] != commit:
            raise ContractError("PR head differs from output commit")
        record = {"number": pull["number"], "url": pull["html_url"], "opened_by": pull["user"]["login"],
                  "commit": commit}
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

    def _authorize_merge(self, db, task, app, number, commit):
        verification = task["verification"]
        if not verification or verification["verdict"] != "pass" or verification["reviewed_commit"] != commit:
            raise ContractError("Passing independent verification of the output commit required")
        pull = app.pull(number)
        if pull["head"]["sha"] != commit:
            raise _HeadMoved(pull["head"]["sha"])
        if (pull.get("base") or {}).get("ref") != github_app.base_branch(task["policy"]):
            raise ContractError("PR target branch moved; verify again")
        if github.human_veto(github.latest_reviews(app.reviews(number))):
            raise ContractError("A human requested changes; escalate instead of merging")
        # Provider reads can outlast the lease even though the SQLite lock prevents takeover.
        self.store.authorize(db)

    def codex_merge(self, task_id, token, app, get, clock=time.monotonic, sleep=time.sleep):
        """Codex checks, approves and merges the exact verified commit, then the read-only gate confirms it.

        Returns the provider receipt, or {"waiting": True, "reason": ...} when checks had not
        settled; the next coordinator turn reruns it.
        """
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "codex_merge")
        verification, pull_request = task["verification"], task.get("pull_request")
        commit = task["output_commit"]
        if not verification or verification["verdict"] != "pass" or verification["reviewed_commit"] != commit:
            raise ContractError("Passing independent verification of the output commit required")
        if not pull_request:
            raise ContractError("Open the PR before merging")
        author = verification["author"]
        summary = author.capitalize() + " verified " + commit + " for " + task_id + ". " + verification["diff_evidence"]
        hooks = _TaskMergeHooks(self, task_id, token, app, pull_request["number"], commit, task["policy"])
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
            if task.get("followup_of") and ancestry is None:
                # Refuse before anything is saved, so the retry with --workspace can still close the escalated issue.
                raise ContractError("Linked follow-up: run complete with --workspace so the manager reads ancestry")
            verification = task["verification"]
            verified = bool(verification) and verification["verdict"] == "pass"
            if evidence["task_id"] != task_id or not verified or evidence["accepted_commit"] != task["output_commit"]:
                raise ContractError("Current verification and accepted commit required")
            receipt = task.get("merge_receipt")
            if not receipt or any(evidence[k] != receipt[k] for k in MERGE_FIELDS):
                raise ContractError("Independent provider confirmation of Codex review and merge required")
            reused = evidence_checks.merged_checks(evidence, task["issue"]["required_checks"],
                                                   verification["checks"], trees)
            completion = dict(evidence, checks_reused=reused) if reused else evidence
            task.update(completion=completion)
            phases.advance(task, "done")
            Store.save(db, task)
            identifier = task["issue"]["identifier"]
            queue_comment(db, task_id + ":completion", identifier, "COMPLETION\n" + json.dumps(completion, indent=2))
            queue_status(db, task_id + ":done", identifier, "Done")
            if not task.get("followup_of"):
                return None
            task["followup_closure"] = self._followup_closure(db, task, evidence, ancestry)
            Store.save(db, task)
            return {"followup_closure": task["followup_closure"]}

    @staticmethod
    def _closure_refused(reason):
        return {"closed": False, "reason": reason}

    def _followup_closure(self, db, task, evidence, ancestry):
        """Close the escalated issue's goal when its four conditions hold, in the order they are checked."""
        from . import followup_draft
        escalated = Store.task(db, task["followup_of"]["task"])
        if escalated["phase"] != "escalated":
            return self._closure_refused("Escalated task is no longer escalated")
        if task["issue"]["repo_id"] != escalated["issue"]["repo_id"]:
            return self._closure_refused("Follow-up repository differs from the escalated repository")
        if task["issue"]["base_commit"] != escalated["output_commit"]:
            return self._closure_refused("Follow-up base is not the escalated output commit")
        if ancestry is None:
            return self._closure_refused("Ancestry not read: run complete with --workspace")
        if (ancestry.get("ancestor") != escalated["output_commit"]
                or ancestry.get("commit") != task["output_commit"]):
            return self._closure_refused("Ancestry read is for other commits")
        if not ancestry.get("descends"):
            return self._closure_refused("Verified head does not descend from the escalated output commit")
        block = (escalated.get("followup_draft") or {}).get("block") or {}
        carried = [criterion for criterion in block.get("acceptance_criteria") or []
                   if isinstance(criterion, str) and criterion.startswith(followup_draft.CARRY_OVER)]
        accepted = task["verification"]["acceptance_evidence"]
        if len(carried) != 1 or not any(item["criterion"] == carried[0] and item["passed"]
                                        for item in accepted):
            return self._closure_refused("Carry-over criterion missing from the passing verification")
        record = {"followup_task": task["id"], "followup_issue": task["issue"]["identifier"],
                  "accepted_commit": evidence["accepted_commit"], "merged_commit": evidence["merged_commit"],
                  "pr_url": evidence["pr_url"]}
        identifier = escalated["issue"]["identifier"]
        # Keyed by the follow-up task too: a later revision's completion must not reuse delivered keys.
        key = escalated["id"] + ":followup:" + task["id"]
        queue_comment(db, key + ":completion", identifier, "FOLLOW-UP COMPLETED\n" + json.dumps(record, indent=2))
        queue_status(db, key + ":done", identifier, "Done")
        previous = escalated.get("followup_completion") or {}
        if previous.get("left_to_person"):
            # A PR once handed to a person stays with the person; automation never retakes it.
            record["left_to_person"] = previous["left_to_person"]
        escalated["followup_completion"] = dict(record, pr_closed=False)
        Store.save(db, escalated)  # Its goal is delivered; the phase stays escalated.
        return {"closed": True}

    def draft_followup(self, task_id, token, draft):
        """Enqueue exactly one narrowed follow-up draft for an escalated task; send nothing."""
        from . import followup_draft
        validate("followup-draft", draft)
        with self.store.transaction() as db:
            task = Store.task(db, task_id)
            if task["phase"] != "escalated":
                raise ContractError("Only an escalated task can get a follow-up draft (phase: "
                                    + task["phase"] + ")")
            task = self._owned(db, task_id, token, "draft_followup")
            if draft["task_id"] != task_id:
                raise ContractError("Draft names another task")
            if not task.get("pull_request") or task["pull_request"].get("commit") != task["output_commit"]:
                raise ContractError("Escalated output commit is not published on its pull request; "
                                    "run open-pr for it first")
            issue = task["issue"]
            if db.execute("SELECT 1 FROM followups WHERE issue=?", (issue["issue_id"],)).fetchone():
                raise ContractError("Escalated issue already has a follow-up")
            if db.execute("SELECT 1 FROM followups WHERE followup_issue=? OR (repo_id=? AND base_commit=?)",
                          (issue["issue_id"], issue["repo_id"], issue["base_commit"])).fetchone():
                raise ContractError("A follow-up issue cannot get its own follow-up")
            for path in draft["allowed_scope"]:
                safe_path(path)
                if not within(path, issue["allowed_scope"]):
                    raise ContractError("Follow-up scope must stay inside the escalated task's scope: "
                                        + path)
            open_corrections = followup_draft.open_corrections(task)
            mapped = [item["correction"] for item in draft["corrections"]]
            if sorted(mapped) != sorted(open_corrections):
                raise ContractError("Draft corrections must map each open correction exactly once")
            for item in draft["corrections"]:
                if (item["criterion"] not in draft["acceptance_criteria"]
                        or item["criterion"].startswith(followup_draft.CARRY_OVER)):
                    raise ContractError("Correction maps to no draft acceptance criterion: "
                                        + item["correction"])
            built = followup_draft.build(task, draft)
            snapshot = dict(built["block"], issue_id="followup-draft", identifier=issue["identifier"],
                            project_id=issue["project_id"], kind="executable", dependencies=[],
                            status="open", repo_labels=issue.get("repo_labels", []),
                            updated_at=issue["updated_at"])
            try:
                validate("issue", snapshot)
                if not validate_registered_issue(self.registry, snapshot):
                    raise ContractError("Follow-up repository/project is not registered")
                matches = re.findall(r"```contract-master\s*\n(.*?)\n```", built["body"], re.S)
                if len(matches) != 1 or json.loads(matches[0]) != built["block"]:
                    raise ContractError("Built follow-up block does not parse")
            except ValueError as exc:
                # ContractError is a ValueError; a malformed embedded block is caught too.
                raise ContractError("Built follow-up block is invalid: " + str(exc)) from None
            draft_key = task_id + ":followup:draft"
            Store.enqueue(db, draft_key, issue["identifier"], built["payload"])
            queue_comment(db, task_id + ":followup:comment", issue["identifier"], built["comment"])
            db.execute("INSERT INTO followups(issue,task,repo_id,base_commit,draft_key,followup_issue)"
                       " VALUES(?,?,?,?,?,NULL)",
                       (issue["issue_id"], task_id, issue["repo_id"], task["output_commit"], draft_key))
            task["followup_draft"] = {"draft": draft, "block": built["block"]}
            Store.save(db, task)
            return {"task_id": task_id, "draft_key": draft_key, "block": built["block"],
                    "labels": built["payload"]["labels"]}

    def close_escalated_pr(self, task_id, token, app):
        """Close the escalated task's PR as the App that opened it, once its follow-up completed."""
        with self.store.transaction() as db:
            task = self._owned(db, task_id, token, "close_escalated_pr")
            if not (task.get("followup_closure") or {}).get("closed"):
                raise ContractError("Follow-up closure did not complete for this task")
            if not task.get("followup_of"):
                raise ContractError("Task is not a linked follow-up")
            escalated = Store.task(db, task["followup_of"]["task"])
            record, pull_request = escalated.get("followup_completion"), escalated.get("pull_request")
            if not record or not pull_request:
                raise ContractError("Escalated task has no follow-up completion or pull request")
            if task["issue"]["repo_id"] != escalated["issue"]["repo_id"]:
                raise ContractError("Follow-up repository differs from the escalated repository")
            number, escalated_id, expected = pull_request["number"], escalated["id"], escalated["output_commit"]
        if record.get("pr_closed") is True:
            return {"closed": True, "already": True}
        if record.get("left_to_person"):
            return dict(record["left_to_person"], closed=False, number=number)
        pull = app.pull(number)
        if pull.get("merged"):
            return self._record_merged(escalated_id, number)
        head = self._pull_head(pull)
        if record.get("close_attempted") and pull.get("state") != "closed":
            # A close may already have landed and been reopened by a person: never close again.
            return self._leave_to_person(escalated_id, number, head,
                                         "Escalated PR is open after an attempted close; a person decides")
        if head != expected:
            # New work on the escalated branch was never shown to be superseded: write nothing.
            return self._leave_to_person(escalated_id, number, head,
                                         "Escalated PR head moved after escalation; a person decides")
        marker = "<!-- contract-master:" + escalated_id + ":followup-close -->"
        body = ("Superseded by follow-up " + record["followup_issue"] + ", merged in " + record["pr_url"]
                + " (" + record["merged_commit"] + ").\n\n" + marker)
        comments = app.issue_comments(number)
        if not any(marker in (comment.get("body") or "") for comment in comments):
            with self.store.transaction() as db:
                self.store.authorize(db)
                app.comment(number, body)
        if pull["state"] == "open":
            with self.store.transaction() as db:
                self.store.authorize(db)
                escalated = Store.task(db, escalated_id)
                escalated["followup_completion"]["close_attempted"] = True
                Store.save(db, escalated)
            with self.store.transaction() as db:
                self.store.authorize(db)
                app.close_pull(number)
        # GitHub's close has no head condition: read the PR back and record only what it shows.
        after = app.pull(number)
        if after.get("merged"):
            return self._record_merged(escalated_id, number)
        head = self._pull_head(after)
        if head != expected:
            return self._leave_to_person(escalated_id, number, head,
                                         "Escalated PR head moved before the close; a person decides")
        if after.get("state") != "closed":
            return self._leave_to_person(escalated_id, number, head,
                                         "Escalated PR is open again after the close; a person decides")
        with self.store.transaction() as db:
            escalated = Store.task(db, escalated_id)
            escalated["followup_completion"]["pr_closed"] = True
            Store.save(db, escalated)
        return {"closed": True, "number": number}

    @staticmethod
    def _pull_head(pull):
        head = (pull.get("head") or {}).get("sha")
        if not head:
            raise ContractError("Escalated PR head is unreadable")
        return head

    def _record_merged(self, escalated_id, number):
        # A person merged it: nothing to close or comment. Record it so the closure is no longer pending.
        with self.store.transaction() as db:
            escalated = Store.task(db, escalated_id)
            escalated["followup_completion"].update(pr_closed=True, pr_merged=True)
            Store.save(db, escalated)
        return {"closed": False, "merged": True, "number": number}

    def _leave_to_person(self, escalated_id, number, head, reason):
        """Stop automation for this PR: recorded once, no longer pending, and a rerun repeats it."""
        left = {"reason": reason, "head": head}
        with self.store.transaction() as db:
            escalated = Store.task(db, escalated_id)
            escalated["followup_completion"]["left_to_person"] = left
            Store.save(db, escalated)
        return dict(left, closed=False, number=number)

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
        keys = {"task_id", "pr_url", "state", "actor", "head_sha", "reason"}
        if (not isinstance(evidence, dict) or set(evidence) != keys
                or not all(isinstance(v, str) and v for v in evidence.values())):
            raise ContractError("Settlement evidence needs exactly: " + ", ".join(sorted(keys)))
        if evidence["state"] not in ("merged", "closed") or not re.fullmatch(r"[0-9a-f]{40}", evidence["head_sha"]):
            raise ContractError("Settlement evidence needs state merged or closed and a full head commit")
        with self.store.transaction(write=False) as db:
            task = self._settleable(db, task_id, token, evidence)
        reads = github.RepoReads(task["policy"]["url"], get)
        facts = reads.pull_facts(github.pr_number(reads, evidence["pr_url"]))
        if evidence["state"] == "merged":
            agrees = facts["merged"] and facts["merged_by"] == evidence["actor"]
        else:
            agrees = facts["state"] == "closed" and not facts["merged"] and facts["closed_by"] == evidence["actor"]
        if not agrees or facts["head_sha"] != evidence["head_sha"]:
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
        if task["blocked"] != "Issue is closed":
            raise ContractError("Only a task whose issue is closed can settle outside the manager")
        try:
            github.pr_number(github.RepoReads(task["policy"]["url"], None), evidence["pr_url"])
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
