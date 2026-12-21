"""Follow-up issue lifecycle (ADR-0001): link, draft, closure, pending check, and escalated PR close.

Owns the `followups` table and every `followup_*` field on task records (`followup_of`,
`followup_draft`, `followup_closure`, `followup_completion`).
"""
import json
import re

from . import evidence as evidence_checks
from .contracts import (APPROVAL_LABEL, ContractError, finding_text, is_correction, safe_path, validate,
                        validate_registered_issue, within)
from .store import Store

CARRY_OVER = "The escalated issue's criteria that passed at attempt 2 still hold:"
IDENTIFIER = re.compile(r"^([A-Z][A-Z0-9]*)-[0-9]+$")


def carry_over_criterion(passed):
    """The manager's exact carry-over criterion, listing the passed criteria in task order."""
    if not passed:
        return CARRY_OVER + "\n- (none)"
    return CARRY_OVER + "".join("\n- " + criterion for criterion in passed)


def passed_criteria(task):
    """The escalated issue's criteria that passed at attempt 2, in the issue's order."""
    evidence = {item["criterion"]: item["passed"] for item in task["verification"]["acceptance_evidence"]}
    return [criterion for criterion in task["issue"]["acceptance_criteria"] if evidence.get(criterion)]


def team_key(identifier):
    """The Linear team key: the part before the last hyphen of an issue identifier."""
    match = IDENTIFIER.fullmatch(identifier)
    if not match:
        raise ContractError("Issue identifier does not name a Linear team: " + str(identifier))
    return match.group(1)


def open_corrections(task):
    """The texts of the escalated task's blocking findings."""
    return [finding_text(finding) for finding in (task["verification"] or {}).get("corrections", [])
            if is_correction(finding)]


def comment_text(task, draft_data):
    """The escalation comment: root cause, then each open correction and its criterion."""
    mapping = {item["correction"]: item["criterion"] for item in draft_data["corrections"]}
    lines = ["FOLLOW-UP DRAFTED", "Root cause:", draft_data["root_cause"].rstrip(), "", "Open corrections:"]
    for correction in open_corrections(task):
        if correction not in mapping:
            raise ContractError("Correction maps to no draft acceptance criterion: " + correction)
        lines.append("- " + correction + " -> " + mapping[correction])
    lines.append("")
    lines.append("The follow-up issue will appear as a related issue of this one once the outbox sends it;"
                 " it carries " + APPROVAL_LABEL + ".")
    return "\n".join(lines) + "\n"


def build(task, draft_data):
    """Build the machine block, readable body, outbox payload and escalation comment."""
    issue = task["issue"]
    criteria = [criterion for criterion in draft_data["acceptance_criteria"]
                if not criterion.startswith(CARRY_OVER)]
    criteria.append(carry_over_criterion(passed_criteria(task)))
    block = {"repo_id": issue["repo_id"], "base_commit": task["output_commit"], "goal": draft_data["goal"],
             "allowed_scope": draft_data["allowed_scope"], "acceptance_criteria": criteria,
             "required_checks": issue["required_checks"]}
    body = draft_data["description"].rstrip() + "\n\n```contract-master\n" + json.dumps(block, indent=2) + "\n```\n"
    labels = [APPROVAL_LABEL] + sorted({label for label in issue.get("repo_labels", []) if label != APPROVAL_LABEL})
    payload = {"kind": "draft_issue", "title": draft_data["title"], "body": body,
               "team": team_key(issue["identifier"]), "project": issue["project_id"],
               "labels": labels, "related": issue["identifier"]}
    return {"block": block, "body": body, "payload": payload, "comment": comment_text(task, draft_data)}


def link(db, issue_id):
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


def _completion_open(completion):
    """True while an escalated task's PR closure has neither closed nor been merged."""
    return bool(completion) and completion.get("pr_closed") is not True


def closure_pending(db, task):
    """True when a done follow-up may still recover its ownership token to finish PR closure or handoff."""
    if task["phase"] != "done" or not (task.get("followup_closure") or {}).get("closed"):
        return False
    escalated = Store.task(db, task["followup_of"]["task"])
    record = escalated.get("followup_completion") or {}
    # A hand-off to a person stays recoverable too, so its handoff and release can still run.
    return record.get("followup_task") == task["id"] and _completion_open(record)


def pending_closures(db):
    """Escalated tasks whose PR closure did not finish; the next turn runs close-escalated-pr again.

    An entry with `left_to_person` needs no rerun: its handoff and release are still due.
    """
    result = []
    for row in db.execute("SELECT id,data FROM tasks ORDER BY id").fetchall():
        task = json.loads(row["data"])
        completion = task.get("followup_completion")
        if not _completion_open(completion):
            continue
        entry = {"escalated_task": row["id"], "issue": (task.get("issue") or {}).get("identifier"),
                 "followup_task": completion["followup_task"],
                 "pr": (task.get("pull_request") or {}).get("url")}
        left = completion.get("left_to_person")
        if left:
            # Listed until the follow-up task is released, so its handoff is not lost.
            owned = db.execute("SELECT 1 FROM ownership WHERE task=?", (completion["followup_task"],)).fetchone()
            if not owned:
                continue
            entry["left_to_person"] = left["reason"]
        result.append(entry)
    return result


def require_ancestry(task, ancestry):
    """Refuse completing a linked follow-up without an ancestry read before any write happens."""
    if task.get("followup_of") and ancestry is None:
        raise ContractError("Linked follow-up: run complete with --workspace so the manager reads ancestry")


def _closure_refused(reason):
    return {"closed": False, "reason": reason}


def close_on_complete(db, task, evidence, ancestry):
    """Close the escalated issue's goal when ADR-0001's four conditions hold, or None if not a follow-up."""
    if not task.get("followup_of"):
        return None
    escalated = Store.task(db, task["followup_of"]["task"])
    if escalated["phase"] != "escalated":
        return _closure_refused("Escalated task is no longer escalated")
    if task["issue"]["repo_id"] != escalated["issue"]["repo_id"]:
        return _closure_refused("Follow-up repository differs from the escalated repository")
    if task["issue"]["base_commit"] != escalated["output_commit"]:
        return _closure_refused("Follow-up base is not the escalated output commit")
    if ancestry is None:
        return _closure_refused("Ancestry not read: run complete with --workspace")
    if (ancestry.get("ancestor") != escalated["output_commit"]
            or ancestry.get("commit") != task["output_commit"]):
        return _closure_refused("Ancestry read is for other commits")
    if not ancestry.get("descends"):
        return _closure_refused("Verified head does not descend from the escalated output commit")
    block = (escalated.get("followup_draft") or {}).get("block") or {}
    carried = [criterion for criterion in block.get("acceptance_criteria") or []
               if isinstance(criterion, str) and criterion.startswith(CARRY_OVER)]
    accepted = task["verification"]["acceptance_evidence"]
    if len(carried) != 1 or not any(item["criterion"] == carried[0] and item["passed"]
                                    for item in accepted):
        return _closure_refused("Carry-over criterion missing from the passing verification")
    record = {"followup_task": task["id"], "followup_issue": task["issue"]["identifier"],
              "accepted_commit": evidence["accepted_commit"], "merged_commit": evidence["merged_commit"],
              "pr_url": evidence["pr_url"]}
    identifier = escalated["issue"]["identifier"]
    # Keyed by the follow-up task too: a later revision's completion must not reuse delivered keys.
    key = escalated["id"] + ":followup:" + task["id"]
    Store.enqueue(db, key + ":completion", identifier,
                  {"kind": "comment", "body": "FOLLOW-UP COMPLETED\n" + json.dumps(record, indent=2)})
    Store.enqueue(db, key + ":done", identifier, {"kind": "status", "state": "Done"})
    previous = escalated.get("followup_completion") or {}
    if previous.get("left_to_person"):
        # A PR once handed to a person stays with the person; automation never retakes it.
        record["left_to_person"] = previous["left_to_person"]
    escalated["followup_completion"] = dict(record, pr_closed=False)
    Store.save(db, escalated)  # Its goal is delivered; the phase stays escalated.
    return {"closed": True}


def draft(db, registry, task, draft_data):
    """Validate and enqueue the one narrowed follow-up draft for an owned escalated task."""
    task_id = task["id"]
    if draft_data["task_id"] != task_id:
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
    for path in draft_data["allowed_scope"]:
        safe_path(path)
        if not within(path, issue["allowed_scope"]):
            raise ContractError("Follow-up scope must stay inside the escalated task's scope: " + path)
    corrections = open_corrections(task)
    mapped = [item["correction"] for item in draft_data["corrections"]]
    if sorted(mapped) != sorted(corrections):
        raise ContractError("Draft corrections must map each open correction exactly once")
    for item in draft_data["corrections"]:
        if (item["criterion"] not in draft_data["acceptance_criteria"]
                or item["criterion"].startswith(CARRY_OVER)):
            raise ContractError("Correction maps to no draft acceptance criterion: " + item["correction"])
    built = build(task, draft_data)
    snapshot = dict(built["block"], issue_id="followup-draft", identifier=issue["identifier"],
                    project_id=issue["project_id"], kind="executable", dependencies=[],
                    status="open", repo_labels=issue.get("repo_labels", []),
                    updated_at=issue["updated_at"])
    try:
        validate("issue", snapshot)
        if not validate_registered_issue(registry, snapshot):
            raise ContractError("Follow-up repository/project is not registered")
        matches = re.findall(r"```contract-master\s*\n(.*?)\n```", built["body"], re.S)
        if len(matches) != 1 or json.loads(matches[0]) != built["block"]:
            raise ContractError("Built follow-up block does not parse")
    except ValueError as exc:
        # ContractError is a ValueError; a malformed embedded block is caught too.
        raise ContractError("Built follow-up block is invalid: " + str(exc)) from None
    draft_key = task_id + ":followup:draft"
    Store.enqueue(db, draft_key, issue["identifier"], built["payload"])
    Store.enqueue(db, task_id + ":followup:comment", issue["identifier"],
                  {"kind": "comment", "body": built["comment"]})
    db.execute("INSERT INTO followups(issue,task,repo_id,base_commit,draft_key,followup_issue)"
               " VALUES(?,?,?,?,?,NULL)",
               (issue["issue_id"], task_id, issue["repo_id"], task["output_commit"], draft_key))
    task["followup_draft"] = {"draft": draft_data, "block": built["block"]}
    Store.save(db, task)
    return {"task_id": task_id, "draft_key": draft_key, "block": built["block"],
            "labels": built["payload"]["labels"]}


def prepare_pr_close(db, task):
    """Validate an owned follow-up task and return the escalated PR close target."""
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
    return {"record": record, "number": pull_request["number"],
            "escalated_id": escalated["id"], "expected": escalated["output_commit"]}


def _record_merged(store, escalated_id, number):
    # A person merged it: nothing to close or comment. Record it so the closure is no longer pending.
    with store.transaction() as db:
        escalated = Store.task(db, escalated_id)
        escalated["followup_completion"].update(pr_closed=True, pr_merged=True)
        Store.save(db, escalated)
    return {"closed": False, "merged": True, "number": number}


def _leave_to_person(store, escalated_id, number, head, reason):
    """Stop automation for this PR: recorded once, no longer pending, and a rerun repeats it."""
    left = {"reason": reason, "head": head}
    with store.transaction() as db:
        escalated = Store.task(db, escalated_id)
        escalated["followup_completion"]["left_to_person"] = left
        Store.save(db, escalated)
    return dict(left, closed=False, number=number)


def close_escalated_pr(store, target, app):
    """Close the escalated task's PR as the App that opened it, once its follow-up completed."""
    record, number = target["record"], target["number"]
    escalated_id, expected = target["escalated_id"], target["expected"]
    if record.get("pr_closed") is True:
        return {"closed": True, "already": True}
    if record.get("left_to_person"):
        return dict(record["left_to_person"], closed=False, number=number)
    pull = app.reads.pull(number)
    if pull.merged:
        return _record_merged(store, escalated_id, number)
    head = pull.head_sha
    if record.get("close_attempted") and pull.state != "closed":
        # A close may already have landed and been reopened by a person: never close again.
        return _leave_to_person(store, escalated_id, number, head,
                                "Escalated PR is open after an attempted close; a person decides")
    if head != expected:
        # New work on the escalated branch was never shown to be superseded: write nothing.
        return _leave_to_person(store, escalated_id, number, head,
                                "Escalated PR head moved after escalation; a person decides")
    marker = "<!-- contract-master:" + escalated_id + ":followup-close -->"
    body = ("Superseded by follow-up " + record["followup_issue"] + ", merged in " + record["pr_url"]
            + " (" + record["merged_commit"] + ").\n\n" + marker)
    if not any(marker in text for text in app.reads.comments(number)):
        with store.transaction() as db:
            store.authorize(db)
            app.comment(number, body)
    if pull.state == "open":
        with store.transaction() as db:
            store.authorize(db)
            escalated = Store.task(db, escalated_id)
            escalated["followup_completion"]["close_attempted"] = True
            Store.save(db, escalated)
        with store.transaction() as db:
            store.authorize(db)
            app.close_pull(number)
    # GitHub's close has no head condition: read the PR back and record only what it shows.
    after = app.reads.pull(number)
    if after.merged:
        return _record_merged(store, escalated_id, number)
    head = after.head_sha
    if head != expected:
        return _leave_to_person(store, escalated_id, number, head,
                                "Escalated PR head moved before the close; a person decides")
    if after.state != "closed":
        return _leave_to_person(store, escalated_id, number, head,
                                "Escalated PR is open again after the close; a person decides")
    with store.transaction() as db:
        escalated = Store.task(db, escalated_id)
        escalated["followup_completion"]["pr_closed"] = True
        Store.save(db, escalated)
    return {"closed": True, "number": number}


def read_ancestry(read_task, task_id, workspace):
    """Ancestry read from Git in `workspace` for a linked follow-up, else None."""
    if not workspace:
        return None
    task = read_task(task_id)
    linkage = task.get("followup_of") if isinstance(task, dict) else None
    if not isinstance(linkage, dict):
        return None
    escalated = read_task(linkage["task"])
    return evidence_checks.descends(workspace, escalated["output_commit"], task["output_commit"])


def escalated_repo(read_task, task_id):
    """Return `(task, escalated_repo_id)` for a linked follow-up; refuse ordinary tasks."""
    task = read_task(task_id)
    if not task.get("followup_of"):
        raise ContractError("Task is not a linked follow-up")
    # The App that opened the escalated PR acts on the escalated repository, not the follow-up's.
    escalated = read_task(task["followup_of"]["task"])
    return task, escalated["issue"]["repo_id"]
