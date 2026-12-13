"""Pure builders for the one follow-up draft an escalation may enqueue. No I/O.

The manager validates the draft and owns every write; these functions only turn a
validated draft and the escalated task into the machine block, readable body, outbox
payload and comment text.
"""
import json
import re

from .contracts import ContractError
from .manager import APPROVAL_LABEL, finding_text, is_correction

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


def comment_text(task, draft):
    """The escalation comment: root cause, then each open correction and its criterion."""
    mapping = {item["correction"]: item["criterion"] for item in draft["corrections"]}
    lines = ["FOLLOW-UP DRAFTED", "Root cause:", draft["root_cause"].rstrip(), "", "Open corrections:"]
    for correction in open_corrections(task):
        if correction not in mapping:
            raise ContractError("Correction maps to no draft acceptance criterion: " + correction)
        lines.append("- " + correction + " -> " + mapping[correction])
    lines.append("")
    lines.append("The follow-up issue will appear as a related issue of this one once the outbox sends it;"
                 " it carries " + APPROVAL_LABEL + ".")
    return "\n".join(lines) + "\n"


def build(task, draft):
    """Build the machine block, readable body, outbox payload and escalation comment."""
    issue = task["issue"]
    criteria = [criterion for criterion in draft["acceptance_criteria"] if not criterion.startswith(CARRY_OVER)]
    criteria.append(carry_over_criterion(passed_criteria(task)))
    block = {"repo_id": issue["repo_id"], "base_commit": task["output_commit"], "goal": draft["goal"],
             "allowed_scope": draft["allowed_scope"], "acceptance_criteria": criteria,
             "required_checks": issue["required_checks"]}
    body = draft["description"].rstrip() + "\n\n```contract-master\n" + json.dumps(block, indent=2) + "\n```\n"
    labels = [APPROVAL_LABEL] + sorted({label for label in issue.get("repo_labels", []) if label != APPROVAL_LABEL})
    payload = {"kind": "draft_issue", "title": draft["title"], "body": body,
               "team": team_key(issue["identifier"]), "project": issue["project_id"],
               "labels": labels, "related": issue["identifier"]}
    return {"block": block, "body": body, "payload": payload, "comment": comment_text(task, draft)}
