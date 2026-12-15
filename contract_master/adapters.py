"""Orca API boundary: bounded reads/writes and pure worker command preparation."""
import json
import os
import re
import subprocess
from .contracts import ContractError, ProviderError, digest, validate
from .manager import APPROVAL_LABEL, LABEL_PREFIX, MANUAL_LABEL, OPS_LABEL, validate_registered_issue
from .outbox import BeforeSendError, Outbox, RefusedBeforeWrite


class Orca:
    def __init__(self, executable=None):
        # Resolve once. Never fall through to Linux's GNOME screen reader.
        default = "orca-dev" if os.environ.get("ORCA_DEV_REPO_ROOT") else "orca-ide"
        self.executable = executable or os.environ.get("ORCA_CLI_COMMAND") or default

    def call(self, *argv, body=None):
        try:
            result = subprocess.run([self.executable, *argv, "--json"], input=body, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError("Orca CLI did not complete: " + type(exc).__name__) from exc
        try:
            value = json.loads(result.stdout)
        except ValueError as exc:
            raise ProviderError("Orca returned an unreadable receipt") from exc
        if result.returncode or not value.get("ok", True):
            # Keep typed error/nextSteps for exact recovery; never replay a mutation here.
            raise ProviderError(json.dumps(value.get("error", value)))
        return value.get("result", value)

    def project_issues(self, project, workspace):
        cursor = None
        while True:
            args = ["linear", "list-issues", "--project", project, "--workspace", workspace, "--limit", "100"]
            if cursor:
                args += ["--cursor", cursor]
            result = self.call(*args)
            if result.get("meta", {}).get("partial"):
                raise ProviderError("Partial project listing; reconciliation must retry")
            yield from result["issues"]
            if not result.get("truncated", False) and not result.get("meta", {}).get("hasMore", False):
                return
            next_cursor = result.get("nextCursor") or result.get("meta", {}).get("nextCursor")
            if not next_cursor or next_cursor == cursor:
                raise ProviderError("Truncated listing without progress cursor")
            cursor = next_cursor

    def issue(self, issue_id, workspace):
        result = self.call("linear", "issue", issue_id, "--workspace", workspace, "--full")
        meta = result.get("meta", {})
        if meta.get("partial") is not False or meta.get("includeErrors") != []:
            raise ProviderError("Incomplete issue context")
        for section in ("comments", "children", "relations"):
            details = meta.get("sections", {}).get(section, {})
            # Orca sets children.mayHaveMore at the depth limit as well as at the cap
            # (1.4.308). Only the direct children matter here, and capReached is set
            # whenever any level hit its cap, so for children capReached alone decides.
            complete = details.get("capReached") is False and (
                section == "children" or details.get("hasMore") is False)
            if not isinstance(result.get(section), list) or not complete:
                raise ProviderError("Required issue context is truncated")
        return result

    def worker_command(self, task, orca_task_id, run_id, runner, request_id, workspace,
                       server_repo_id=None, name=None):
        """Return argv for coordinator review. This method NEVER launches a process.

        A runner with an `environment` names a paired Orca server. Since Orca 1.4.274 the
        worker is placed there with `--on <server>`; `--environment <server>` is refused
        (`agent_server_route_refused`). The Run, Task and mailbox stay on this Orca and the
        worker is addressed by Dispatch id. `--worktree current` is not valid with `--on`,
        so the worker gets a new top-level worktree in the server's own checkout, named by
        `server_repo_id`: the `repoId` of that server's `project setups` row, read at start
        time. It differs from this machine's id, and a local path means nothing there.

        A runner with an `instabox_box` runs on an instabox worker box that pauses when
        idle and drops its pairing; `wake_argv` resumes it and must run before `argv`,
        then `connect_argv` starts the tunnel that carries the pairing. The tunnel runs
        only on demand: starting it requests an SSH certificate, which wakes a paused box,
        so `release_argv` stops it once no dispatch is active on the box.
        """
        validate("runner", runner)
        if not runner["enabled"] or runner["mode"] != "live":
            raise ContractError("Runner has no verified live integration")
        if runner.get("environment"):
            if not server_repo_id:
                raise ContractError("Runner on a paired server needs that server's repo id (project setups repoId)")
            placement = ["--on", runner["environment"], "--worktree", "new-top-level",
                         "--repo", f"id:{server_repo_id}",
                         "--name", name or os.path.basename(str(workspace).rstrip("/")), "--setup", "skip"]
        else:
            placement = ["--worktree", workspace]
        spec = json.dumps({"target": task["allowed_scope"], "change": task["acceptance_criteria"],
                           "constraints": "Use only the pinned plan/context. One task writer. No Linear writes.",
                           "ownership": workspace, "task": task}, indent=2)
        box = runner.get("instabox_box")
        tunnel = ["systemctl", "--user", "{}", "instabox-worker-tunnel"]
        return {"spec": spec, "wake_argv": ["instabox", "wake", box] if box else None,
                "connect_argv": [part.format("restart") for part in tunnel] if box else None,
                "release_argv": [part.format("stop") for part in tunnel] if box else None,
                "argv": [self.executable, "orchestration", "worker-start", "--task", orca_task_id,
                "--run", run_id, *placement, "--agent", runner["agent"],
                "--retry-request", request_id, "--json"]}


HANDOFF_RE = re.compile(r"^\s*(?:#{1,6}\s*)?(?:\*\*)?HANDOFF\b")


def latest_handoff(full):
    """Newest HANDOFF-marked comment of a fully read issue, or its verified absence.

    `Orca.issue` already refuses a truncated comment list; an unreadable comment fails
    closed too, so absence is only reported over every comment of the issue.
    """
    comments = full.get("comments")
    if not isinstance(comments, list):
        raise ProviderError("Issue comments missing from provider context")
    newest = None
    for item in comments:
        created = item.get("createdAt") if isinstance(item, dict) else None
        body = item.get("body") if isinstance(item, dict) else None
        if not isinstance(created, str) or not re.match(r"\d{4}-\d\d-\d\dT", created) or not isinstance(body, str):
            raise ProviderError("Unreadable comment in provider context")
        if HANDOFF_RE.match(body) and (newest is None or created > newest["createdAt"]):
            newest = {"id": item.get("id"), "createdAt": created, "body": body}
    return {"issue": full["issue"]["identifier"], "comment_count": len(comments), "handoff": newest}


def provider_status(state_type):
    """Map a Linear workflow state type to the manager's issue/dependency status."""
    if state_type == "completed":
        return "done"
    return "canceled" if state_type in ("canceled", "duplicate") else "open"


def _block_matches(issue):
    return re.findall(r"```contract-master\s*\n(.*?)\n```", issue.get("description") or "", re.S)


def _label_names(issue):
    labels = issue.get("labels")
    if not isinstance(labels, list):
        return set()
    return {str(label.get("name", "")).lower() for label in labels if isinstance(label, dict)}


def normalize(full):
    issue = full["issue"]
    matches = _block_matches(issue)
    if len(matches) != 1:
        raise ContractError("Missing one complete contract-master block; goal, scope and acceptance required")
    data = json.loads(matches[0])
    # Identity, project, dependency facts, parent kind and status come from Linear, never the block.
    allowed = {"repo_id", "base_commit", "goal", "allowed_scope", "acceptance_criteria", "required_checks"}
    if set(data) != allowed:
        raise ContractError("Automation block contains missing or unauthorized fields")
    state = issue["state"]["type"]
    if not isinstance(issue.get("labels"), list):
        raise ContractError("Issue labels missing from provider context")
    repo_labels = sorted({label["name"] for label in issue["labels"] if label["name"].startswith(LABEL_PREFIX)})
    dependencies = []
    for relation in full.get("relations", []):
        # Installed Orca relation shape is normalized by its provider; unknown shapes fail closed.
        if relation.get("type") == "blocks":
            if relation.get("direction") == "inbound" and relation.get("relationship") == "blockedBy":
                dependencies.append(relation["relatedIssue"]["id"])
            elif relation.get("direction") == "outbound" and relation.get("relationship") == "blocks":
                continue
            else:
                raise ContractError("Ambiguous directional dependency relation")
        elif relation.get("type") not in ("related", "duplicate"):
            raise ContractError("Unknown dependency relation shape")
    data.update(issue_id=issue["id"], identifier=issue["identifier"], project_id=issue["project"]["id"],
                kind="tracking" if full.get("children") else "executable", dependencies=dependencies,
                status=provider_status(state), repo_labels=repo_labels,
                updated_at=issue["updatedAt"])
    return validate("issue", data)


def awaiting_approval(issue):
    """True while the issue still carries the label Claude adds to every issue it writes."""
    return APPROVAL_LABEL in _label_names(issue)


# Advice only: an issue over this many acceptance criteria gets a split warning, never a refusal.
ACCEPTANCE_CRITERIA_LIMIT = 6


def validate_issue(registry, full):
    """Validate a full Linear issue read-only against registry policy before approval."""
    issue = full["issue"]
    held = awaiting_approval(issue)
    if full.get("children"):
        if _block_matches(issue):
            raise ContractError("Tracking parent must not carry a contract-master block")
        return {"valid": True, "identifier": issue["identifier"], "kind": "tracking",
                "awaiting_approval": held, "status": provider_status(issue["state"]["type"]),
                "warnings": []}
    snapshot = normalize(full)
    if not validate_registered_issue(registry, snapshot):
        raise ContractError("Unregistered project/repository")
    count = len(snapshot["acceptance_criteria"])
    warnings = []
    if count > ACCEPTANCE_CRITERIA_LIMIT:
        warnings.append("More than " + str(ACCEPTANCE_CRITERIA_LIMIT) + " acceptance criteria ("
                        + str(count) + "); consider splitting")
    return {"valid": True, "identifier": snapshot["identifier"], "repo_id": snapshot["repo_id"],
            "kind": snapshot["kind"], "awaiting_approval": held, "status": snapshot["status"],
            "dependencies": snapshot["dependencies"], "warnings": warnings}


class Intake:
    def __init__(self, manager, orca, workspace):
        self.manager, self.orca, self.workspace = manager, orca, workspace

    def reconcile(self):
        """Full project reconciliation, one bounded invocation; Orca owns cadence."""
        projects = {p for r in self.manager.registry["repositories"].values() for p in r["linear_projects"]}
        outcomes = []
        failed_refreshes = set()
        for project in sorted(projects):
            # A failed listing still aborts the pass: without it the project cannot be enumerated.
            for summary in self.orca.project_issues(project, self.workspace):
                try:
                    outcomes.append(self._triage(summary))
                except ProviderError as exc:
                    failed_refreshes.add(summary["id"])
                    # A failed read says nothing about the issue: no comment, no fencing. The next pass retries.
                    outcomes.append({"queued": False, "issue": summary.get("identifier"),
                                     "reason": "Provider read failed: " + str(exc), "retry": True})
        outcomes.extend(self.manager.reconsider(exclude=failed_refreshes))
        return outcomes

    def _triage(self, summary):
        full = self.orca.issue(summary["identifier"], self.workspace)
        state = full["issue"]["state"]["type"]
        self.manager.dependency(summary["id"], provider_status(state), full["issue"]["updatedAt"])
        if awaiting_approval(full["issue"]):
            # Unapproved Claude-written issue: hold it silently until a person removes the label.
            reason = "Awaiting approval: remove the " + APPROVAL_LABEL + " label"
            self.manager.invalidate_issue(summary["id"], reason)
            return {"queued": False, "issue": summary["identifier"], "reason": reason}
        if full.get("children"):
            reason = "Tracking parent; executable children own the work"
            self.manager.invalidate_issue(summary["id"], reason)
            return {"queued": False, "issue": summary["identifier"], "reason": reason}
        labels = _label_names(full["issue"])
        if MANUAL_LABEL in labels or (OPS_LABEL in labels and not _block_matches(full["issue"])):
            reason = "Manual/ops issue; automation skipped"
            self.manager.invalidate_issue(summary["id"], reason)
            return {"queued": False, "issue": summary["identifier"], "reason": reason}
        try:
            snapshot = normalize(full)
            related = [r["relatedIssue"] for r in full.get("relations", []) if "relatedIssue" in r]
            references = {issue["id"]: issue.get("identifier") for issue in related}
            for dep in snapshot["dependencies"]:
                if not references.get(dep):
                    raise ContractError("Dependency identifier missing from provider context")
                dependency = self.orca.issue(references[dep], self.workspace)["issue"]
                self.manager.dependency(dep, provider_status(dependency["state"]["type"]), dependency["updatedAt"])
            return self.manager.intake(snapshot)
        except ProviderError:
            raise
        except (ValueError, KeyError, TypeError) as exc:
            # Human-authored issues remain visible but cannot dispatch without complete scope.
            self.manager.invalidate_issue(summary["id"], str(exc))
            if provider_status(state) != "open":
                # Settled human issues need no clarification; never comment on closed history.
                return {"queued": False, "issue": summary["identifier"], "reason": "Settled in Linear: " + str(exc)}
            Outbox(self.manager.store).enqueue("incomplete:" + digest([summary["id"], str(exc)]), summary["identifier"],
                {"kind": "comment", "body": "TRIAGE: " + str(exc)})
            return {"queued": False, "issue": summary["identifier"], "reason": str(exc)}


class LinearTransport:
    KEY_LINE = "Contract Master outbox key: "

    def __init__(self, orca, workspace):
        self.orca, self.workspace = orca, workspace

    @staticmethod
    def marker(entry):
        return "<!-- contract-master:" + digest(entry["key"]) + " -->"

    @staticmethod
    def _description(issue):
        """A listed or full issue's description; an unreadable shape is a provider fault, never 'no match'."""
        if not isinstance(issue, dict):
            raise ProviderError("Unreadable description for issue")
        identifier = str(issue.get("identifier") or "issue")
        if "description" not in issue:
            raise ProviderError("Unreadable description for " + identifier)
        description = issue["description"]
        if description is None:
            return ""
        if isinstance(description, str):
            return description
        raise ProviderError("Unreadable description for " + identifier)

    def _is_drafted(self, issue, payload, key_digest):
        """True only for the issue this draft created: same title and the exact visible key line."""
        title = issue.get("title")
        if not isinstance(title, str) or title.strip() != payload["title"].strip():
            return False
        return any(line == self.KEY_LINE + key_digest
                   for line in self._description(issue).splitlines())

    def _lookup(self, entry):
        payload = json.loads(entry["payload"])
        if payload["kind"] == "draft_issue":
            return self._lookup_draft(entry, payload)
        full = self.orca.issue(entry["issue"], self.workspace)
        if payload["kind"] == "status":
            if full["issue"]["state"]["name"] == payload["state"]:
                return {"observed_state": payload["state"]}, full
        else:
            for comment in full.get("comments", []):
                if self.marker(entry) in comment.get("body", ""):
                    return {"comment_id": comment["id"], "reconciled": True}, full
        return None, full

    def _lookup_draft(self, entry, payload):
        """Find the follow-up by its visible key digest in the payload project; never write."""
        key_digest = digest(entry["key"])
        found = [issue for issue in self.orca.project_issues(payload["project"], self.workspace)
                 if key_digest in self._description(issue)]
        if not found:
            return None, None
        if len(found) > 1:
            raise RefusedBeforeWrite("More than one follow-up issue carries outbox key " + key_digest)
        summary = found[0]
        full = self.orca.issue(summary["identifier"], self.workspace)
        self._description(full["issue"])
        related = any(relation.get("type") == "related"
                      and (relation.get("relatedIssue") or {}).get("identifier") == payload["related"]
                      for relation in full.get("relations") or [])
        if not related:
            return None, full
        issue = full["issue"]
        if not self._is_drafted(issue, payload, key_digest):
            return None, full
        return {"issue_id": issue["id"], "identifier": issue["identifier"], "related": True}, full

    def lookup(self, entry):
        receipt, _ = self._lookup(entry)
        return receipt

    def absent(self, entry):
        """True only when a fresh read finds no issue carrying this draft's outbox key; never writes."""
        payload = json.loads(entry["payload"])
        if payload["kind"] != "draft_issue":
            return False
        key_digest = digest(entry["key"])
        return not any(key_digest in self._description(issue)
                       for issue in self.orca.project_issues(payload["project"], self.workspace))

    @staticmethod
    def _validate_draft(payload):
        """Refuse an unsafe draft before any provider read or write."""
        if set(payload) != {"kind", "title", "body", "team", "project", "labels", "related"}:
            raise ContractError("draft_issue payload must carry exactly kind, title, body, team, project, "
                                "labels and related")
        labels = payload["labels"]
        if not isinstance(labels, list) or APPROVAL_LABEL not in labels:
            raise ContractError("draft_issue payload must carry needs-approval")

    def _send_draft(self, entry, payload, found, authorize):
        key_digest = digest(entry["key"])
        body = (payload["body"].rstrip() + "\n\n" + self.KEY_LINE + key_digest + "\n\n"
                + self.marker(entry))
        if found is None:
            if authorize is not None:
                authorize()
            labels = []
            for label in payload["labels"]:
                labels += ["--label", label]
            receipt = self.orca.call("linear", "create", "--title", payload["title"], "--team", payload["team"],
                                     "--project", payload["project"], *labels, "--workspace", self.workspace,
                                     "--body-file", "-", body=body)
            created = receipt.get("issue") if isinstance(receipt, dict) else receipt
            if not isinstance(created, dict) or not all(
                    isinstance(created.get(field), str) and created[field] for field in ("id", "identifier")):
                raise ProviderError("Unreadable create receipt")
            issue_id, identifier = created["id"], created["identifier"]
        else:
            issue = found["issue"]
            identifier = issue["identifier"]
            if not self._is_drafted(issue, payload, key_digest):
                raise RefusedBeforeWrite("Issue " + identifier + " carries outbox key " + key_digest
                                         + " but its title or key line differs from the draft; an operator"
                                         + " must restore them or delete the issue")
            issue_id = issue["id"]
        if authorize is not None:
            authorize()
        self.orca.call("linear", "relation", "add", identifier, "--related", payload["related"],
                       "--type", "related", "--workspace", self.workspace)
        return {"issue_id": issue_id, "identifier": identifier, "related": True}

    def send(self, entry, authorize=None):
        payload = json.loads(entry["payload"])
        if payload["kind"] == "draft_issue":
            self._validate_draft(payload)
        # Read first also handles a previous accepted write whose local ack was interrupted.
        try:
            existing, full = self._lookup(entry)
        except Exception as exc:
            # An ambiguous duplicate draft is a contract fault, not an outage; keep it typed.
            if payload["kind"] == "draft_issue" and isinstance(exc, ContractError) \
                    and not isinstance(exc, ProviderError):
                raise
            raise BeforeSendError("Linear unavailable before any write") from exc
        if existing:
            return existing
        if payload["kind"] == "draft_issue":
            return self._send_draft(entry, payload, full, authorize)
        if payload["kind"] == "comment":
            if authorize is not None:
                authorize()
            return self.orca.call("linear", "comment", "add", entry["issue"], "--workspace", self.workspace,
                                  "--body-file", "-", body=payload["body"] + "\n\n" + self.marker(entry))
        if payload["kind"] == "status":
            current = full["issue"]["state"]
            if current["type"] in ("completed", "canceled", "duplicate"):
                raise ContractError("Closed issue state must be reconciled by Claude before update")
            if authorize is not None:
                authorize()
            return self.orca.call("linear", "status", "set", entry["issue"], "--workspace", self.workspace,
                                  "--to", payload["state"])
        raise ContractError("Unsupported outbox operation")
