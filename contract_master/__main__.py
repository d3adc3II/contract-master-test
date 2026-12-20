"""One-shot manager operations; the Orca coordinator drives every next action."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from . import brief, context, evidence, github, github_app, governance, preflight, turns
from .adapters import Intake, LinearTransport, Orca, latest_handoff, validate_issue
from .contracts import ContractError, ROOT
from .manager import Manager
from .outbox import Outbox, SendNotAttempted
from .store import Store

REPORT = ("task", "token", "file")
SETTLEMENT = ("task", "token", "settlement_evidence")

# Subcommand -> positional arguments, in help order.
COMMANDS = {
    "doctor": (),
    "reconcile": (),
    "flush": (),
    "flush-one": (),
    "recover-not-sent": ("file",),
    "validate-issue": ("issue",),
    "latest-handoff": ("issue",),
    "export-handoffs": (),
    "intake": ("file",),
    "inspect-checkout": ("task", "workspace", "commit"),
    "run-checks": ("target", "workspace", "commit"),
    "show": ("task",),
    "tasks": (),
    "outbox-list": (),
    "claim": ("task", "owner", "workspace", "branch"),
    "pin-context": REPORT,
    "plan": REPORT,
    "implementation": REPORT,
    "verify": REPORT,
    "complete": REPORT,
    "draft-followup": ("task", "token"),
    "close-escalated-pr": ("task", "token"),
    "handoff": REPORT,
    "orca-receipt": REPORT,
    "prepare-dispatch": ("task", "token", "runner"),
    "observe-head": ("task", "token", "commit"),
    "confirm-merge": ("task", "token", "pr_url"),
    "open-pr": ("task", "token"),
    "codex-merge": ("task", "token"),
    "release": SETTLEMENT,
    "supersede": SETTLEMENT,
    "settle-external": REPORT,
    "bundle": ("commit",),
    "antigravity-verify": ("checkout", "prompt", "schema", "output"),
    "codex-verify": ("checkout", "prompt", "schema", "output"),
    "turn-start": (),
    "turn-claim": (),
    "turn-renew": ("lease",),
    "turn-end": ("lease",),
    "turn-check": (),
    "turn-brief": (),
    "preflight": (),
    "review-refresh": (),
    "review-scan": (),
    "review-gap": (),
    "review-list": (),
    "review-show": ("key",),
    "review-inspect": ("key", "workspace"),
    "review-verify": ("key", "file"),
    "review-merge": ("key",),
    "review-confirm": ("key", "file"),
}

# Commands that take (task, token, JSON report file).
REPORT_METHODS = {
    "pin-context": "pin_context",
    "plan": "record_plan",
    "implementation": "implementation",
    "verify": "verify",
    "complete": "complete",
    "draft-followup": "draft_followup",
    "handoff": "handoff",
    "orca-receipt": "record_orca_receipt",
}

LEASE_COMMANDS = set(REPORT_METHODS) | {
    "intake", "reconcile", "claim", "prepare-dispatch", "observe-head", "confirm-merge",
    "open-pr", "codex-merge", "close-escalated-pr", "release", "supersede", "settle-external", "flush", "flush-one",
    "recover-not-sent", "export-handoffs",
    "review-refresh", "review-scan", "review-gap", "review-verify", "review-merge", "review-confirm",
}


def read(path):
    return json.loads(Path(path).read_text())


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--registry", default=str(ROOT / "config/registry.json"))
    root.add_argument("--database", default=str(ROOT / ".state/manager.sqlite3"))
    sub = root.add_subparsers(dest="command", required=True)
    for name, positionals in COMMANDS.items():
        command = sub.add_parser(name)
        for argument in positionals:
            command.add_argument(argument)
        if name in ("prepare-dispatch", "open-pr", "codex-merge", "review-merge", "close-escalated-pr"):
            command.add_argument("--live", action="store_true")
        if name in LEASE_COMMANDS:
            command.add_argument("--lease", required=True)
        if name == "draft-followup":
            command.add_argument("--file", required=True)
        if name in ("turn-start", "turn-renew"):
            command.add_argument("--minutes", type=int, default=turns.DEFAULT_MINUTES)
        if name == "bundle":
            command.add_argument("--destination", default=str(ROOT / ".state/context"))
        if name == "preflight":
            command.add_argument("--hold", action="store_true")
        if name in ("reconcile", "review-list"):
            command.add_argument("--summary", action="store_true")
        if name == "tasks":
            command.add_argument("--issue")
        if name == "verify":
            # The verifier's own output, so the record can only raise a finding (D3S-202).
            # Enforced in run(): the generated command sheet must keep its size cap.
            command.add_argument("--verifier-output")
        if name in ("complete", "review-confirm"):
            # A checkout holding both commits: the manager compares their trees itself (D3S-198).
            command.add_argument("--workspace")
    return root


def run(args):
    registry = read(args.registry)
    command = args.command
    if command.startswith("review-"):
        return review_commands(Store(args.database), registry, args)
    if command == "antigravity-verify":
        from . import antigravity
        return antigravity.run(args.checkout, args.prompt, args.schema, args.output)
    if command == "codex-verify":
        from . import codex_verify
        return codex_verify.run(args.checkout, args.prompt, args.schema, args.output)
    if command == "turn-brief":
        return brief.turn_brief(Store(args.database), registry, Orca())
    if command == "preflight":
        store = Store(args.database)
        return preflight.run(turns.TurnLease(store), preflight_steps(store, registry, args), args.hold)
    if command.startswith("turn-"):
        lease = turns.TurnLease(Store(args.database))
        if command == "turn-start":
            return lease.start(args.minutes)
        if command == "turn-claim":
            return preflight.claim(lease, Path.home() / preflight.HELD_RESULT)
        if command == "turn-renew":
            return lease.renew(args.lease, args.minutes)
        return lease.end(args.lease) if command == "turn-end" else lease.check()
    manager = Manager(args.database, registry, lease=getattr(args, "lease", None))
    if command == "verify":
        if not args.verifier_output:
            raise ContractError("verify requires --verifier-output PATH")
        return manager.verify(args.task, args.token, read(args.file), read(args.verifier_output))
    if command == "complete":
        report = read(args.file)
        task = manager.task(args.task)
        return manager.complete(args.task, args.token, report, trees=completion_trees(args, report),
                                ancestry=completion_ancestry(manager, args, task))
    if command in REPORT_METHODS:
        return getattr(manager, REPORT_METHODS[command])(args.task, args.token, read(args.file))
    if command == "doctor":
        from .readiness import report
        return report(registry)
    if command == "bundle":
        docs = sorted({d for r in registry["repositories"].values() for d in r["required_context"]})
        return context.build(ROOT, args.commit, docs, args.destination, registry["reviewed_master_commits"])
    if command == "intake":
        return manager.intake(read(args.file))
    if command == "inspect-checkout":
        from .evidence import inspect_checkout
        task = manager.task(args.task)
        issue = task["issue"]
        checks = {key: task["policy"]["checks"][key] for key in issue["required_checks"]}
        return inspect_checkout(args.workspace, issue["base_commit"], args.commit, issue["allowed_scope"], checks)
    if command == "run-checks":
        return run_checks(manager, Store(args.database), registry, args)
    if command == "show":
        return manager.task(args.task)
    if command == "claim":
        return {"token": manager.claim(args.task, args.owner, args.workspace, args.branch)}
    if command == "prepare-dispatch":
        return manager.prepare_dispatch(args.task, args.token, read(args.runner), args.live)
    if command == "observe-head":
        return manager.observe_head(args.task, args.token, args.commit)
    if command == "confirm-merge":
        from .github import GitHub
        return manager.confirm_merge(args.task, args.token, GitHub(), args.pr_url)
    if command in ("open-pr", "codex-merge", "close-escalated-pr"):
        return github_writes(manager, registry, args)
    if command == "release":
        return manager.release(args.task, args.token, args.settlement_evidence)
    if command == "supersede":
        return manager.supersede(args.task, args.token, args.settlement_evidence)
    if command == "settle-external":
        from .github import GitHub
        return manager.settle_external(args.task, args.token, read(args.file), GitHub())
    if command == "export-handoffs":
        return manager.export_handoffs()
    if command == "reconcile":
        outcomes = Intake(manager, Orca(), registry["linear_workspace"]).reconcile()
        return summarize_reconcile(outcomes) if args.summary else outcomes
    if command == "tasks":
        return list_tasks(manager.store, args.issue)
    if command == "outbox-list":
        return list_outbox(manager.store)
    if command == "latest-handoff":
        return latest_handoff(Orca().issue(args.issue, registry["linear_workspace"]))
    if command == "flush":
        return Outbox(manager.store).flush_all(LinearTransport(Orca(), registry["linear_workspace"]))
    if command == "flush-one":
        return Outbox(manager.store).flush_one(LinearTransport(Orca(), registry["linear_workspace"]))
    if command == "recover-not-sent":
        return Outbox(manager.store).recover_not_sent(read(args.file))
    if command == "validate-issue":
        return validate_issue(registry, Orca().issue(args.issue, registry["linear_workspace"]))
    raise ContractError("Unknown command: " + command)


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


def syntax_sheet():
    """Markdown command sheet for the coordinator prompt, generated from COMMANDS and LEASE_COMMANDS."""
    options = {"reconcile": " [--summary]", "review-list": " [--summary]", "tasks": " [--issue ISSUE]",
               "complete": " [--workspace DIR]", "review-confirm": " [--workspace DIR]",
               "turn-start": " [--minutes N]", "turn-renew": " [--minutes N]", "bundle": " [--destination DIR]",
               "preflight": " [--hold]"}
    lines = []
    for name, positionals in COMMANDS.items():
        words = [name, *(argument.upper() for argument in positionals)]
        if name in ("prepare-dispatch", "open-pr", "codex-merge", "review-merge", "close-escalated-pr"):
            words.append("[--live]")
        if name == "draft-followup":
            words.append("--file FILE")
        if name in LEASE_COMMANDS:
            words.append("--lease LEASE")
        lines.append("- `" + " ".join(words) + options.get(name, "") + "`")
    return "\n".join(lines) + "\n"


def github_writes(manager, registry, args):
    """Dry run by default: report intended calls and blockers without touching GitHub or the task."""
    from . import github_app
    task = manager.task(args.task)
    if args.command == "close-escalated-pr":
        # The App that opened the escalated PR acts on the escalated repository, not the follow-up's.
        if not task.get("followup_of"):
            raise ContractError("Task is not a linked follow-up")
        escalated = manager.task(task["followup_of"]["task"])
        repo = registry["repositories"][escalated["issue"]["repo_id"]]
    else:
        repo = registry["repositories"][task["issue"]["repo_id"]]
    role = "pr" if args.command in ("open-pr", "close-escalated-pr") else "merge"
    if not args.live:
        if args.command == "close-escalated-pr":
            steps = ["read escalated PR", "comment with follow-up link once", "close PR if open"]
        elif role == "pr":
            steps = ["find PR for " + str(task["branch"]), "push output commit if needed", "open PR if missing"]
        else:
            steps = ["read PR and reviews", "post " + github_app.CHECK_NAME, "approve exact commit",
                     "wait up to 60 s for checks to settle", "merge with sha", "confirm-merge"]
        return {"dry_run": True, "phase": task["phase"], "output_commit": task["output_commit"], "steps": steps,
                "blockers": github_app.problems(repo)}
    blockers = github_app.problems(repo)
    if not registry["automation_enabled"] or not repo["merge_gate_audited"] or blockers:
        raise ContractError("Live GitHub writes are not enabled: " + "; ".join(blockers or ["activation gates"]))
    app = github_app.RepoApp(repo, role)
    if args.command == "close-escalated-pr":
        return manager.close_escalated_pr(args.task, args.token, app)
    if role == "pr":
        return manager.open_pr(args.task, args.token, app)
    from .github import GitHub
    return manager.codex_merge(args.task, args.token, app, GitHub())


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
    return governance.Governance(store, registry, lease=args.lease).refresh(ROOT, current,
                                                         governance.git_run)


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

    return engine.merge(args.key, github_app.RepoApp(repo, "merge"),
                        github.GitHub(), read_base_tip)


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


def review_commands(store, registry, args):
    engine = governance.Governance(store, registry, lease=getattr(args, "lease", None))
    if args.command == "review-refresh":
        return review_refresh(store, registry, args)
    if args.command == "review-scan":
        return review_scan(store, registry, args)
    if args.command == "review-gap":
        return review_gap(store, registry, args)
    if args.command == "review-list":
        return summarize_reviews(engine.list()) if args.summary else engine.list()
    if args.command == "review-show":
        record = engine.get(args.key)
        if not record:
            raise ContractError("Unknown governance record")
        return record
    if args.command == "review-inspect":
        return review_inspect(store, registry, args)
    if args.command == "review-verify":
        return engine.verify(args.key, read(args.file))
    if args.command == "review-merge":
        return review_merge(store, registry, args)
    if args.command == "review-confirm":
        report = read(args.file)
        return engine.confirm(args.key, report, trees=completion_trees(args, report))
    raise ContractError("Unknown command: " + args.command)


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
