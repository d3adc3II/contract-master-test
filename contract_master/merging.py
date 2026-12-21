"""One merge routine for codex-merge and review-merge.

The routine checks, approves and merges the exact verified head as the registered
Codex App. PR, review and check-run reads use the App's token (`app.reads`); check status
for the wait uses the owner's `reads`. Each path passes hooks for its own state:

- guard(pull): path checks on an open `github.Pull` (head, target branch, base); the hook
  records any reset and raises.
- authorize(): context manager around one provider write; re-reads and rechecks.
- intent(step), step(name, value): records progress.
- stop(reason): records a stop; the routine then raises for escalation.
- wait(reason): records that checks had not settled; the next turn retries.

GitHub may refuse a merge for a few seconds after the check is posted (405
"Required status check ... is expected"). The routine reads the PR again and
waits for it to settle within one bounded deadline, instead of escalating.
"""
import time
from . import github_app
from .contracts import ContractError, ProviderError

POLL_SECONDS = 5
WAIT_SECONDS = 60
MERGEABLE = ("clean", "unstable", "has_hooks")
SETTLING = ("blocked", "unknown")
REFUSALS = (405, 409, 422)


def _stop(hooks, reason):
    hooks.stop(reason)
    raise ContractError(reason + "; escalate instead of merging")


def _read(app, hooks, number, head):
    """The open PR after its path guards, or None when it is already merged at the head."""
    pull = app.reads.pull(number)
    if pull.merged:
        if pull.head_sha != head:
            _stop(hooks, "PR merged at a head that was not verified")
        return None
    hooks.guard(pull)
    return pull


def _reviews(app, hooks, number):
    reviews = app.reads.reviews(number)
    if reviews.veto:
        _stop(hooks, "A human requested changes")
    return reviews


def run(app, reads, hooks, *, number, head, identity, author, summary,
        clock=time.monotonic, sleep=time.sleep):
    """Return {"outcome": "merged"} or {"outcome": "waiting", "reason": ...}; raise on any stop."""
    deadline = clock() + WAIT_SECONDS  # one bound for the whole run, reads and writes included
    if not identity or app.login != identity.get("login"):
        raise ContractError("Merge App does not match the registered merge identity")
    pull = _read(app, hooks, number, head)
    if pull is None:
        return {"outcome": "merged"}
    if not pull.author.login:
        # Without the author the self-approval check below cannot be trusted.
        raise ProviderError("GitHub PR reply is unreadable; preserve review state")
    if pull.author == (identity["login"], identity["type"]):
        raise ContractError("The merge App cannot approve a PR it opened")
    reviews = _reviews(app, hooks, number)
    if not app.reads.check_passed(head, github_app.CHECK_NAME, app.app_id):
        hooks.intent("check")
        with hooks.authorize():
            app.create_check(head, summary, author=author)
    hooks.step("check", head)
    if not reviews.approved_by(identity, head):
        hooks.intent("approve")
        with hooks.authorize():
            app.approve(number, head, github_app.verification_title(author) + " for " + head)
    hooks.step("approved", head)
    return _merge(app, reads, hooks, number, head, clock, sleep, deadline)


def _merge(app, reads, hooks, number, head, clock, sleep, deadline):
    refusals, refusal = 0, ""
    while True:
        pull = _read(app, hooks, number, head)
        if pull is None:
            return {"outcome": "merged"}
        _reviews(app, hooks, number)
        state = pull.mergeable_state or "unknown"
        if pull.draft:
            _stop(hooks, "PR is a draft")
        if state not in MERGEABLE + SETTLING:
            _stop(hooks, "PR is not mergeable (" + state + ")")
        if state in MERGEABLE:
            if refusals >= 2:  # refused again although a fresh read still shows it mergeable
                _stop(hooks, "PR is not mergeable: " + refusal)
            hooks.intent("merge")
            try:
                with hooks.authorize():
                    app.merge(number, head)
                return {"outcome": "merged"}
            except github_app.GitHubWriteError as exc:
                if exc.status not in REFUSALS:
                    raise
                # Never retried on the code alone: the next read decides (moved head, merged,
                # still settling); a second refusal while mergeable stops.
                refusals, refusal = refusals + 1, str(exc)
            sleep(POLL_SECONDS)
            continue
        if clock() >= deadline:
            checks = reads.checks(head)
            required = reads.required_checks(pull.base_ref)
            failed = sorted(set(checks["failed"]) & set(required))
            if state == "blocked" and failed:
                _stop(hooks, "Required check failed: " + ", ".join(failed))
            reason = ("Checks did not settle within " + str(WAIT_SECONDS) + " s (" + state
                      + "; pending: " + (", ".join(checks["pending"]) or "none")
                      + "; failed: " + (", ".join(checks["failed"]) or "none") + "); retry next turn")
            hooks.wait(reason)
            return {"outcome": "waiting", "reason": reason}
        sleep(min(POLL_SECONDS, deadline - clock()))
