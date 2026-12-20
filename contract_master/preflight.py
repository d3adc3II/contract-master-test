"""Idle-skip before a coordinator turn (docs/plans/preflight-idle-skip.md).

Runs the reads and the Linear/governance discovery a turn starts with, under its own lease,
without Claude. Idle only when every rule holds; anything else, including an exception, is work.
It never flushes, goes live, opens a PR or merges: `steps` offers no such call.
"""
import json
import os
from pathlib import Path

from .contracts import ContractError

IDLE_EXIT = 3
# Written by the automation's precheck (config/orca-automation.json), under the user's home.
HELD_RESULT = ".local/state/contract-master/preflight-hold.json"
# Governance phases a turn leaves alone: an `ineligible` record (for example `owner-merge`) is
# merged by a person (docs/operations/coordinator-phases.md, Governance).
NO_WORK = ("ineligible",)


def work(rows):
    """Rows a turn must act on: any but an ineligible record; a scan retry always counts."""
    return [row for row in rows or [] if row.get("retry") or row.get("phase") not in NO_WORK]


def idle_reason(brief, reconcile, refresh_error, gaps, scan, reviews, outbox):
    """None when idle; otherwise the first rule that fails, in the design's order."""
    rules = (
        ("brief incomplete", brief.get("complete") is not True),
        ("active tasks", bool(brief.get("tasks"))),
        ("pending PR closures", bool(brief.get("pending_closures"))),
        ("open reviews", bool(work(brief.get("reviews")))),
        ("spool files", brief.get("spool") != []),
        ("local handoffs", bool(brief.get("local_handoffs"))),
        ("queued", bool(reconcile.get("queued"))),
        ("retry", bool(reconcile.get("retry"))),
        ("summary failed", "summary_failed" in reconcile or "queued" not in reconcile),
        ("refresh refused", refresh_error is not None),
        ("scan gap", any(row.get("current") is not True for row in gaps)),
        ("scan records", scan is None or bool(work(scan.get("records")))),
        ("open review rows", bool(work(reviews.get("rows")))),
        ("outbox not empty", outbox != []),
    )
    return next((reason for reason, failed in rules if failed), None)


def run(lease_api, steps, hold):
    """Take a lease, run the turn's opening steps, and keep the lease only for `hold` with work."""
    try:
        lease = lease_api.start()["lease"]
    except ContractError:
        return {"idle": False, "reason": "lease held", "lease": None, "brief": None, "reconcile": None,
                "gaps": None, "scan": None, "reviews": None}
    keep = False
    try:
        brief = steps.brief()
        reconcile = steps.reconcile(lease)
        refresh_error, scan = None, None
        try:
            steps.refresh(lease)
        except ContractError as exc:
            refresh_error = str(exc)
        gaps = steps.gap(lease).get("gaps") or []
        if refresh_error is None:
            scan = steps.scan(lease)
        reviews = steps.reviews()
        outbox = steps.outbox()
        reason = idle_reason(brief, reconcile, refresh_error, gaps, scan, reviews, outbox)
        keep = hold and reason is not None
        return {"idle": reason is None, "reason": reason, "lease": lease if keep else None, "brief": brief,
                "reconcile": reconcile, "gaps": gaps, "scan": scan, "reviews": reviews}
    finally:
        if not keep:
            lease_api.end(lease)


def claim(lease_api, held):
    """Take the precheck's held result once, and only while its lease is the live one (D3S-283).

    The atomic rename gives the file to one session. The results stay in the renamed file.
    """
    held = Path(held)
    taken = held.with_name("preflight-claimed.json")
    try:
        os.replace(held, taken)
    except FileNotFoundError:
        return _unclaimed("no precheck result")
    try:
        result = json.loads(taken.read_text())["result"]
        lease, reason = result["lease"], result.get("reason")
    except (ValueError, KeyError, TypeError):
        lease = None
    if not isinstance(lease, str):
        taken.unlink()
        return _unclaimed("no lease in the precheck result")
    try:
        with lease_api.store.transaction() as db:
            lease_api.require(db, lease)
    except ContractError:
        taken.unlink()
        return _unclaimed("the precheck's lease is no longer live")
    except BaseException:
        # For example a locked database: the lease may still be live, so let the turn claim again.
        os.replace(taken, held)
        raise
    return {"claimed": True, "lease": lease, "reason": reason, "file": str(taken)}


def _unclaimed(reason):
    return {"claimed": False, "lease": None, "reason": reason, "file": None}
