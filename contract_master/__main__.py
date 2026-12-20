"""One-shot manager operations; the Orca coordinator drives every next action."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, NamedTuple, Tuple
from . import brief, context, evidence, github, github_app, governance, preflight, turns
from .adapters import Intake, LinearTransport, Orca, latest_handoff, validate_issue
from .contracts import ContractError, ROOT
from .manager import Manager
from .outbox import Outbox, SendNotAttempted
from .store import Store


def read(path):
    return json.loads(Path(path).read_text())


class Call:
    """One command run: its parsed arguments, the registry, and the modules opened for it on demand."""

    def __init__(self, args):
        self.args, self.registry, self.lease = args, read(args.registry), getattr(args, "lease", None)

    def store(self):
        return Store(self.args.database)

    def manager(self):
        return Manager(self.args.database, self.registry, lease=self.lease)

    def governance(self):
        return governance.Governance(self.store(), self.registry, lease=self.lease)

    def turns(self):
        return turns.TurnLease(self.store())

    def outbox(self):
        return Outbox(self.manager().store)

    def linear(self):
        return LinearTransport(Orca(), self.registry["linear_workspace"])

    def linear_issue(self):
        return Orca().issue(self.args.issue, self.registry["linear_workspace"])


class Command(NamedTuple):
    """Everything the parser, the dispatch and the command sheet know about one command."""
    name: str
    positionals: Tuple[str, ...]
    lease: bool  # No default: a new command must say whether it needs the turn lease.
    handler: Callable[[Call], object]
    live: bool = False  # Takes --live; without it the command is a dry run.
    options: Tuple[Tuple[str, dict], ...] = ()  # (flag, add_argument keywords)

    def all_options(self):
        return ((("--live", {"action": "store_true"}),) if self.live else ()) + self.options


def task_report(method):
    """Handler that gives the manager method (task, token, JSON report file)."""
    return lambda call: getattr(call.manager(), method)(call.args.task, call.args.token, read(call.args.file))


REPORT = ("task", "token", "file")
SETTLEMENT = ("task", "token", "settlement_evidence")
VERIFIER = ("checkout", "prompt", "schema", "output")
SUMMARY = ("--summary", {"action": "store_true"})
MINUTES = ("--minutes", {"type": int, "default": turns.DEFAULT_MINUTES, "metavar": "N"})
# A checkout holding both commits: the manager compares their trees itself (D3S-198).
WORKSPACE = ("--workspace", {"metavar": "DIR"})

# One record per command, in help order. Handlers are lambdas so that tests can patch the names they use.
COMMAND_RECORDS = {record.name: record for record in (
    Command("doctor", (), lease=False, handler=lambda call: doctor(call)),
    Command("reconcile", (), lease=True, handler=lambda call: reconcile(call), options=(SUMMARY,)),
    Command("flush", (), lease=True, handler=lambda call: call.outbox().flush_all(call.linear())),
    Command("flush-one", (), lease=True, handler=lambda call: call.outbox().flush_one(call.linear())),
    Command("recover-not-sent", ("file",), lease=True,
            handler=lambda call: call.outbox().recover_not_sent(read(call.args.file))),
    Command("validate-issue", ("issue",), lease=False,
            handler=lambda call: validate_issue(call.registry, call.linear_issue())),
    Command("latest-handoff", ("issue",), lease=False, handler=lambda call: latest_handoff(call.linear_issue())),
    Command("export-handoffs", (), lease=True, handler=lambda call: call.manager().export_handoffs()),
    Command("intake", ("file",), lease=True, handler=lambda call: call.manager().intake(read(call.args.file))),
    Command("inspect-checkout", ("task", "workspace", "commit"), lease=False,
            handler=lambda call: inspect_task_checkout(call.manager(), call.args)),
    Command("run-checks", ("target", "workspace", "commit"), lease=False,
            handler=lambda call: run_checks(call.manager(), call.store(), call.registry, call.args)),
    Command("show", ("task",), lease=False, handler=lambda call: call.manager().task(call.args.task)),
    Command("tasks", (), lease=False, handler=lambda call: list_tasks(call.manager().store, call.args.issue),
            options=(("--issue", {"metavar": "ISSUE"}),)),
    Command("outbox-list", (), lease=False, handler=lambda call: list_outbox(call.manager().store)),
    Command("claim", ("task", "owner", "workspace", "branch"), lease=True,
            handler=lambda call: {"token": call.manager().claim(call.args.task, call.args.owner,
                                                                call.args.workspace, call.args.branch)}),
    Command("pin-context", REPORT, lease=True, handler=task_report("pin_context")),
    Command("plan", REPORT, lease=True, handler=task_report("record_plan")),
    Command("implementation", REPORT, lease=True, handler=task_report("implementation")),
    # The verifier's own output, so the record can only raise a finding (D3S-202).
    Command("verify", REPORT, lease=True,
            handler=lambda call: call.manager().verify(call.args.task, call.args.token, read(call.args.file),
                                                       read(call.args.verifier_output)),
            options=(("--verifier-output", {"required": True, "metavar": "FILE"}),)),
    Command("complete", REPORT, lease=True, handler=lambda call: complete(call.manager(), call.args),
            options=(WORKSPACE,)),
    Command("draft-followup", ("task", "token"), lease=True, handler=task_report("draft_followup"),
            options=(("--file", {"required": True, "metavar": "FILE"}),)),
    Command("close-escalated-pr", ("task", "token"), lease=True, live=True,
            handler=lambda call: close_escalated_pr(call.manager(), call.registry, call.args)),
    Command("handoff", REPORT, lease=True, handler=task_report("handoff")),
    Command("orca-receipt", REPORT, lease=True, handler=task_report("record_orca_receipt")),
    Command("prepare-dispatch", ("task", "token", "runner"), lease=True, live=True,
            handler=lambda call: call.manager().prepare_dispatch(call.args.task, call.args.token,
                                                                 read(call.args.runner), call.args.live)),
    Command("observe-head", ("task", "token", "commit"), lease=True,
            handler=lambda call: call.manager().observe_head(call.args.task, call.args.token, call.args.commit)),
    Command("confirm-merge", ("task", "token", "pr_url"), lease=True,
            handler=lambda call: call.manager().confirm_merge(call.args.task, call.args.token, github.GitHub(),
                                                              call.args.pr_url)),
    Command("open-pr", ("task", "token"), lease=True, live=True,
            handler=lambda call: open_pr(call.manager(), call.registry, call.args)),
    Command("codex-merge", ("task", "token"), lease=True, live=True,
            handler=lambda call: codex_merge(call.manager(), call.registry, call.args)),
    Command("release", SETTLEMENT, lease=True,
            handler=lambda call: call.manager().release(call.args.task, call.args.token,
                                                        call.args.settlement_evidence)),
    Command("supersede", SETTLEMENT, lease=True,
            handler=lambda call: call.manager().supersede(call.args.task, call.args.token,
                                                          call.args.settlement_evidence)),
    Command("settle-external", REPORT, lease=True,
            handler=lambda call: call.manager().settle_external(call.args.task, call.args.token,
                                                                read(call.args.file), github.GitHub())),
    Command("bundle", ("commit",), lease=False, handler=lambda call: bundle(call.registry, call.args),
            options=(("--destination", {"default": str(ROOT / ".state/context"), "metavar": "DIR"}),)),
    Command("antigravity-verify", VERIFIER, lease=False, handler=lambda call: antigravity_verify(call.args)),
    Command("codex-verify", VERIFIER, lease=False, handler=lambda call: codex_verify(call.args)),
    Command("turn-start", (), lease=False, handler=lambda call: call.turns().start(call.args.minutes),
            options=(MINUTES,)),
    Command("turn-claim", (), lease=False,
            handler=lambda call: preflight.claim(call.turns(), Path.home() / preflight.HELD_RESULT)),
    Command("turn-renew", ("lease",), lease=False,
            handler=lambda call: call.turns().renew(call.args.lease, call.args.minutes), options=(MINUTES,)),
    Command("turn-end", ("lease",), lease=False, handler=lambda call: call.turns().end(call.args.lease)),
    Command("turn-check", (), lease=False, handler=lambda call: call.turns().check()),
    Command("turn-brief", (), lease=False,
            handler=lambda call: brief.turn_brief(call.store(), call.registry, Orca())),
    Command("preflight", (), lease=False, handler=lambda call: run_preflight(call),
            options=(("--hold", {"action": "store_true"}),)),
    Command("review-refresh", (), lease=True,
            handler=lambda call: review_refresh(call.store(), call.registry, call.args)),
    Command("review-scan", (), lease=True, handler=lambda call: review_scan(call.store(), call.registry, call.args)),
    Command("review-gap", (), lease=True, handler=lambda call: review_gap(call.store(), call.registry, call.args)),
    Command("review-list", (), lease=False, handler=lambda call: review_list(call.governance(), call.args),
            options=(SUMMARY,)),
    Command("review-show", ("key",), lease=False, handler=lambda call: review_show(call.governance(), call.args)),
    Command("review-inspect", ("key", "workspace"), lease=False,
            handler=lambda call: review_inspect(call.store(), call.registry, call.args)),
    Command("review-verify", ("key", "file"), lease=True,
            handler=lambda call: call.governance().verify(call.args.key, read(call.args.file))),
    Command("review-merge", ("key",), lease=True, live=True,
            handler=lambda call: review_merge(call.store(), call.registry, call.args)),
    Command("review-confirm", ("key", "file"), lease=True,
            handler=lambda call: review_confirm(call.governance(), call.args), options=(WORKSPACE,)),
)}


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--registry", default=str(ROOT / "config/registry.json"))
    root.add_argument("--database", default=str(ROOT / ".state/manager.sqlite3"))
    sub = root.add_subparsers(dest="command", required=True)
    for record in COMMAND_RECORDS.values():
        command = sub.add_parser(record.name)
        for argument in record.positionals:
            command.add_argument(argument)
        if record.lease:
            command.add_argument("--lease", required=True)
        for flag, keywords in record.all_options():
            command.add_argument(flag, **keywords)
    return root


def syntax_sheet():
    """Markdown command sheet for the coordinator prompt, generated from COMMAND_RECORDS."""
    def line(record):
        words = [record.name, *(argument.upper() for argument in record.positionals)]
        for flag, keywords in record.all_options():
            option = " ".join([flag] + ([keywords["metavar"]] if "metavar" in keywords else []))
            words.append(option if keywords.get("required") else "[" + option + "]")
        return "- `" + " ".join(words) + "`"

    records = COMMAND_RECORDS.values()
    return "\n".join(["Need `--lease LEASE`:", "", *(line(record) for record in records if record.lease), "",
                      "Take no `--lease`:", "", *(line(record) for record in records if not record.lease)]) + "\n"


def run(args):
    return COMMAND_RECORDS[args.command].handler(Call(args))


def doctor(call):
    from .readiness import report
    call.manager()  # Opens the database, so an unreadable one is a blocker here too.
    return report(call.registry)


def reconcile(call):
    outcomes = Intake(call.manager(), Orca(), call.registry["linear_workspace"]).reconcile()
    return summarize_reconcile(outcomes) if call.args.summary else outcomes


def bundle(registry, args):
    docs = sorted({d for r in registry["repositories"].values() for d in r["required_context"]})
    return context.build(ROOT, args.commit, docs, args.destination, registry["reviewed_master_commits"])


def antigravity_verify(args):
    from . import antigravity
    return antigravity.run(args.checkout, args.prompt, args.schema, args.output)


def codex_verify(args):
    from . import codex_verify as verifier
    return verifier.run(args.checkout, args.prompt, args.schema, args.output)


def inspect_task_checkout(manager, args):
    from .evidence import inspect_checkout
    task = manager.task(args.task)
    issue = task["issue"]
    checks = {key: task["policy"]["checks"][key] for key in issue["required_checks"]}
    return inspect_checkout(args.workspace, issue["base_commit"], args.commit, issue["allowed_scope"], checks)


def complete(manager, args):
    report = read(args.file)
    task = manager.task(args.task)
    return manager.complete(args.task, args.token, report, trees=completion_trees(args, report),
                            ancestry=completion_ancestry(manager, args, task))


def completion_trees(args, report):
    """Both trees read from Git in --workspace, or None: the merged-commit checks are then required."""
    if not args.workspace:
        return None
    return evidence.tree_match(args.workspace, report["accepted_commit"], report["merged_commit"])


def completion_ancestry(manager, args, task):
    """Ancestry read from Git in --workspace for a linked follow-up, else None."""
    linkage = task.get("followup_of") if isinstance(task, dict) else None
    if not args.workspace or not isinstance(linkage, dict):
        return None
    escalated = manager.task(linkage["task"])
    return evidence.descends(args.workspace, escalated["output_commit"], task["output_commit"])


def list_tasks(store, issue=None):
    with store.transaction(write=False) as db:
        return brief.task_rows(db, issue)


def list_outbox(store):
    with store.transaction(write=False) as db:
        return brief.outbox_rows(db)


def summarize_reconcile(outcomes):
    """Every outcome grouped by reason; the full output goes to a private file under the temp directory."""
    try:
        handle, path = tempfile.mkstemp(prefix="contract-master-reconcile-", suffix=".json")
        with os.fdopen(handle, "w") as stream:
            json.dump(outcomes, stream, indent=2)
    except OSError as exc:
        # Reconcile has already written; never lose its outcomes to a failed summary file.
        return {"summary_failed": str(exc), "outcomes": outcomes}
    queued, retry, unqueued = [], [], {}

    def add(names, name):
        # Reconcile reaches a stored task twice (project listing, then reconsider): list it once.
        if name not in names:
            names.append(name)

    for outcome in outcomes:
        name = outcome.get("issue") or outcome.get("task_id") or "(unnamed)"
        if outcome.get("queued"):
            # The turn claims a queued task by its ID.
            add(queued, " ".join(filter(None, (outcome.get("issue"), outcome.get("task_id")))) or name)
            continue
        if outcome.get("retry"):
            add(retry, name)
        add(unqueued.setdefault(outcome.get("reason") or "(no reason)", []), name)
    return {"full_output": path, "total": len(outcomes), "queued": queued, "retry": retry, "unqueued": unqueued}


def summarize_reviews(records):
    """One short row per open governance record; closed records are only counted."""
    rows, closed = [], {}
    for record in records:
        if record.get("phase") in brief.CLOSED_REVIEWS or record.get("closed_at"):
            closed[record["phase"]] = closed.get(record["phase"], 0) + 1
            continue
        row = {field: record.get(field) for field in brief.REVIEW_FIELDS}
        row["head_sha"] = (row["head_sha"] or "")[:12] or None
        rows.append(row)
    return {"rows": rows, "closed": closed}


def preflight_steps(store, registry, args):
    """The turn's opening steps for `preflight`, each run with the lease preflight holds."""
    def leased(lease):
        return argparse.Namespace(**{**vars(args), "lease": lease})

    def outbox():
        with store.transaction(write=False) as db:
            return brief.outbox_rows(db)

    def reconcile(lease):
        manager = Manager(args.database, registry, lease=lease)
        return summarize_reconcile(Intake(manager, Orca(), registry["linear_workspace"]).reconcile())

    return argparse.Namespace(
        brief=lambda: brief.turn_brief(store, registry, Orca()),
        reconcile=reconcile,
        refresh=lambda lease: review_refresh(store, registry, leased(lease)),
        # Refresh may fast-forward to a merge that changed the registry: read it again after.
        gap=lambda lease: review_gap(store, read(args.registry), leased(lease)),
        scan=lambda lease: review_scan(store, read(args.registry), leased(lease)),
        reviews=lambda: summarize_reviews(governance.Governance(store, read(args.registry)).list()),
        outbox=outbox)


def run_preflight(call):
    store = call.store()
    return preflight.run(turns.TurnLease(store), preflight_steps(store, call.registry, call.args), call.args.hold)


def live_github_write(registry, repo, task, args, role, steps, act):
    """Dry run by default: report intended calls and blockers without touching GitHub or the task."""
    blockers = github_app.problems(repo)
    if not args.live:
        return {"dry_run": True, "phase": task["phase"], "output_commit": task["output_commit"], "steps": steps,
                "blockers": blockers}
    if not registry["automation_enabled"] or not repo["merge_gate_audited"] or blockers:
        raise ContractError("Live GitHub writes are not enabled: " + "; ".join(blockers or ["activation gates"]))
    return act(github_app.RepoApp(repo, role))


def open_pr(manager, registry, args):
    task = manager.task(args.task)
    steps = ["find PR for " + str(task["branch"]), "push output commit if needed", "open PR if missing"]
    return live_github_write(registry, registry["repositories"][task["issue"]["repo_id"]], task, args, "pr", steps,
                             lambda app: manager.open_pr(args.task, args.token, app))


def codex_merge(manager, registry, args):
    task = manager.task(args.task)
    steps = ["read PR and reviews", "post " + github_app.CHECK_NAME, "approve exact commit",
             "wait up to 60 s for checks to settle", "merge with sha", "confirm-merge"]
    return live_github_write(registry, registry["repositories"][task["issue"]["repo_id"]], task, args, "merge", steps,
                             lambda app: manager.codex_merge(args.task, args.token, app, github.GitHub()))


def close_escalated_pr(manager, registry, args):
    task = manager.task(args.task)
    if not task.get("followup_of"):
        raise ContractError("Task is not a linked follow-up")
    # The App that opened the escalated PR acts on the escalated repository, not the follow-up's.
    escalated = manager.task(task["followup_of"]["task"])
    steps = ["read escalated PR", "comment with follow-up link once", "close PR if open"]
    return live_github_write(registry, registry["repositories"][escalated["issue"]["repo_id"]], task, args, "pr",
                             steps, lambda app: manager.close_escalated_pr(args.task, args.token, app))


def clean_checkout(root):
    """Tracked files only: the manager checkout legitimately holds untracked worktrees."""
    status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                            capture_output=True, text=True, check=False)
    return status.returncode == 0 and not status.stdout.strip()


def review_refresh(store, registry, args):
    enabled = [(repo_id, repo) for repo_id, repo in registry["repositories"].items()
               if (repo.get("governance_review") or {}).get("enabled") is True]
    if not enabled:
        return {"refreshed": False}
    branch = governance.git_run(ROOT, "rev-parse", "--abbrev-ref", "HEAD")
    current = branch.stdout.strip() if branch.returncode == 0 else ""
    bases = {github_app.base_branch(repo) for _, repo in enabled}
    if current not in bases:
        raise ContractError("Checkout is not on a governance base branch")
    return governance.Governance(store, registry, lease=args.lease).refresh(ROOT, current, governance.git_run)


def checkout_head(args, command):
    """HEAD of the clean checkout whose own config/registry.json is in use."""
    if Path(args.registry).resolve() != (ROOT / "config/registry.json").resolve():
        raise ContractError(command + " requires the checkout's config/registry.json")
    if not clean_checkout(ROOT):
        raise ContractError(command + " requires a clean checkout")
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=False)
    if head.returncode:
        raise ContractError(command + " cannot read checkout HEAD")
    return head.stdout.strip()


def trusted_checkout(registry, args, reader):
    """Prove, as review-scan does, that the registry in use is the governance base tip's."""
    head = checkout_head(args, args.command)
    governed = [(repo_id, repo) for repo_id, repo in registry["repositories"].items()
                if governance.enabled_for(repo, "governance_review")]
    if not governed:
        raise ContractError("No governance repository proves the registry checkout is current")
    for repo_id, repo in governed:
        if reader.base_tip(github_app.repo_name(repo["url"]), github_app.base_branch(repo)) != head:
            raise ContractError("Registry checkout is not the base branch tip of " + repo_id
                                + "; run review-refresh first")
    return head


def review_scan(store, registry, args, reader=None):
    """Discover open PRs from a clean checkout whose HEAD is the trusted base tip."""
    checkout = checkout_head(args, "review-scan")

    def root_ok(tip):
        return tip == checkout

    engine = governance.Governance(store, registry, lease=args.lease)
    return governance.scan(engine, reader or governance.GitHubReader(), registry, root_ok)


def review_gap(store, registry, args):
    """Record how far the checkout is behind each governance repo, without changing records."""
    if Path(args.registry).resolve() != (ROOT / "config/registry.json").resolve():
        raise ContractError("review-gap requires the checkout's config/registry.json")
    if not clean_checkout(ROOT):
        raise ContractError("review-gap requires a clean checkout")
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=False)
    if head.returncode:
        raise ContractError("review-gap cannot read checkout HEAD")
    engine = governance.Governance(store, registry, lease=args.lease)
    return governance.gaps(engine, governance.GitHubReader(), registry,
                           head.stdout.strip())


def review_inspect(store, registry, args):
    from .evidence import inspect_checkout
    record = governance.Governance(store, registry).get(args.key)
    if not record:
        raise ContractError("Unknown governance record")
    block = governance.policy(registry, record["repo"])
    workspace = Path(args.workspace)
    if context.git(workspace, "rev-parse", "HEAD").decode().strip() != record["head_sha"]:
        raise ContractError("Workspace HEAD differs from the governance head")
    base = subprocess.check_output(["git", "-C", str(workspace), "merge-base",
                                    record["base_sha"], record["head_sha"]],
                                   stderr=subprocess.PIPE).decode().strip()
    return inspect_checkout(workspace, base, record["head_sha"], block["allowed_paths"], record["checks"])


def review_merge(store, registry, args):
    engine = governance.Governance(store, registry, lease=args.lease)
    record = engine.get(args.key)
    if not record:
        raise ContractError("Unknown governance record")
    repo = registry["repositories"].get(record["repo"]) or {}
    steps = ["read PR and reviews", "post " + github_app.CHECK_NAME, "approve exact head",
             "wait up to 60 s for checks to settle", "merge with sha", "read-only confirmation"]
    if not args.live:
        return {"dry_run": True, "phase": record["phase"], "head_sha": record["head_sha"],
                "steps": steps, "blockers": github_app.problems(repo)}
    try:
        governance.policy(registry, record["repo"])
    except ContractError as refusal:
        # Without review authority only a read-back is left: a merge GitHub already made keeps its receipt.
        try:
            return engine.recover(args.key, github.GitHub())
        except ContractError as exc:
            raise ContractError(str(refusal) + "; no merge to recover: " + str(exc)) from None
    blockers = github_app.problems(repo)
    if not registry["automation_enabled"] or not repo.get("merge_gate_audited") or blockers:
        raise ContractError("Live governance merge is not enabled: "
                            + "; ".join(blockers or ["activation gates"]))
    reader = governance.GitHubReader()
    # A stale checkout could still hold a policy that the owner has since narrowed.
    trusted_checkout(registry, args, reader)
    name = github_app.repo_name(repo["url"])
    def read_base_tip():
        return reader.base_tip(name, github_app.base_branch(repo))

    return engine.merge(args.key, github_app.RepoApp(repo, "merge"), github.GitHub(), read_base_tip)


def run_checks(manager, store, registry, args):
    """Sandboxed registry checks at one commit (the merged-commit rerun): a task ID or a `repo#N` governance key."""
    from .evidence import commit_checks
    if "#" in args.target:
        record = governance.Governance(store, registry).get(args.target)
        if not record:
            raise ContractError("Unknown governance record")
        checks = record["checks"]
    else:
        task = manager.task(args.target)
        checks = {key: task["policy"]["checks"][key] for key in task["issue"]["required_checks"]}
    return commit_checks(args.workspace, args.commit, checks)


def review_list(engine, args):
    return summarize_reviews(engine.list()) if args.summary else engine.list()


def review_show(engine, args):
    record = engine.get(args.key)
    if not record:
        raise ContractError("Unknown governance record")
    return record


def review_confirm(engine, args):
    report = read(args.file)
    return engine.confirm(args.key, report, trees=completion_trees(args, report))


def main():
    args = parser().parse_args()
    result = run(args)
    try:
        print(json.dumps({"ok": True, "result": result}, indent=2))
    except BaseException:
        # `preflight --hold` keeps its lease only for a turn that reads this result.
        if args.command == "preflight" and result.get("lease"):
            turns.TurnLease(Store(args.database)).end(result["lease"])
        raise
    if args.command == "preflight" and result.get("idle") is True:
        sys.exit(preflight.IDLE_EXIT)


if __name__ == "__main__":
    try:
        main()
    # SubprocessError covers failed or timed-out git/gh calls, so errors stay JSON.
    except (ContractError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        failure = {"ok": False, "error": str(exc)}
        if isinstance(exc, SendNotAttempted):
            failure["recovery"] = exc.recovery
        print(json.dumps(failure), file=sys.stderr)
        sys.exit(1)
