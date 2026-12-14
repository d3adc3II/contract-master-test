"""Read-only start-of-turn brief: the open work in one bounded output, without ownership tokens.

Every manager read uses one `transaction(write=False)`. Linear is read only for the latest
HANDOFF of each active task's issue; a failed read is reported per issue and clears the
top-level `complete` flag, so a partial brief is never mistaken for verified absence.
"""
import json
import os
from pathlib import Path
from .adapters import latest_handoff
from .contracts import ProviderError

TASK_FIELDS = ("phase", "attempt", "blocked", "needs_replan", "output_commit", "workspace", "branch")
REVIEW_FIELDS = ("key", "phase", "head_sha", "url", "reason")
CLOSED_REVIEWS = ("done", "closed", "escalated")


def default_spool():
    return Path("/tmp/contract-master-outbox-recovery-" + str(os.getuid()))


def task_rows(db, issue=None, active_only=False):
    """Compact task rows: no ownership tokens, policy or plan; `show` has the full record."""
    result = []
    for row in db.execute("SELECT id,active,data FROM tasks ORDER BY id").fetchall():
        task = json.loads(row["data"])
        identifier = (task.get("issue") or {}).get("identifier")
        if (issue and identifier != issue) or (active_only and not row["active"]):
            continue
        result.append({"id": row["id"], "issue": identifier, "active": bool(row["active"]),
                       **{field: task.get(field) for field in TASK_FIELDS}})
    return result


def outbox_rows(db):
    """Undelivered outbox entries in send order, with each body cut to 200 characters."""
    result = []
    for row in db.execute("SELECT sequence,key,issue,payload,status FROM outbox "
                          "WHERE status!='delivered' ORDER BY sequence").fetchall():
        payload = json.loads(row["payload"])
        result.append({"sequence": row["sequence"], "key": row["key"], "issue": row["issue"],
                       "status": row["status"], "kind": payload.get("kind"),
                       "body": str(payload.get("body") or payload.get("state") or "")[:200]})
    return result


def review_rows(db):
    rows = db.execute("SELECT data FROM pr_reviews ORDER BY key").fetchall()
    records = [json.loads(row[0]) for row in rows]
    return [{field: record.get(field) for field in REVIEW_FIELDS}
            for record in records
            if record.get("phase") not in CLOSED_REVIEWS and not record.get("closed_at")]


def scan_rows(db):
    rows = db.execute("SELECT repo, data FROM scan_state ORDER BY repo").fetchall()
    return [json.loads(row[1]) for row in rows]


def pending_closures(db):
    """Escalated tasks whose PR closure did not finish; the next turn runs close-escalated-pr again.

    An entry with `left_to_person` needs no rerun: its handoff and release are still due.
    """
    result = []
    for row in db.execute("SELECT id,data FROM tasks ORDER BY id").fetchall():
        task = json.loads(row["data"])
        completion = task.get("followup_completion")
        if not completion or completion.get("pr_closed") is True:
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


def turn_brief(store, registry, orca, spool=None):
    with store.transaction(write=False) as db:
        tasks = task_rows(db, active_only=True)
        closures = pending_closures(db)
        reviews = review_rows(db)
        scan = scan_rows(db)
        outbox = outbox_rows(db)
    brief = {"complete": True, "tasks": tasks, "pending_closures": closures, "reviews": reviews,
             "scan": scan, "outbox": outbox}
    if any(item.get("error") for item in scan):
        brief["complete"] = False
    spool = Path(spool) if spool else default_spool()
    try:
        brief["spool"] = sorted(str(path) for path in spool.glob("*.json")) if spool.exists() else []
        if spool.exists():
            list(spool.iterdir())  # glob hides an unreadable directory; this does not
    except OSError as exc:
        brief.update(complete=False, spool=None, spool_error=str(exc))
    handoff_dir = store.path.parent / "handoffs"
    brief["local_handoffs"] = [row["id"] for row in tasks if (handoff_dir / (row["id"] + ".json")).is_file()]
    brief["handoffs"] = {}
    for identifier in sorted({row["issue"] for row in tasks}, key=str):
        if not identifier:
            brief["complete"] = False
            continue
        try:
            found = latest_handoff(orca.issue(identifier, registry["linear_workspace"]))
            brief["handoffs"][identifier] = {"complete": True, "comment_count": found["comment_count"],
                                             "handoff": found["handoff"]}
        except ProviderError as exc:
            brief["complete"] = False
            brief["handoffs"][identifier] = {"complete": False, "error": str(exc)}
    return brief
