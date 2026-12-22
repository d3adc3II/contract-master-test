"""Review of PRs that are not Linear tasks: a person's registry/doc PRs (`governance_review`) and
Renovate's dependency PRs (`dependency_review`, D3S-191). No Linear or task writes."""
import collections
import copy
import json
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import evidence as evidence_checks, github, github_app, merging
from .contracts import ContractError, ProviderError, digest, safe_path, validate, within
from .store import Store
from .turns import TurnLease

# Legal phase changes of a governance record; None is a record not saved yet. Task phases: phases.py.
TRANSITIONS = {
    None: ("verifying", "ineligible", "closed"),
    "verifying": ("awaiting_merge", "changes_requested", "escalated", "ineligible", "closed"),
    "changes_requested": ("verifying", "awaiting_merge", "escalated", "ineligible", "closed"),
    "awaiting_merge": ("verifying", "merged", "escalated", "ineligible", "closed"),
    "ineligible": ("verifying",),
    "closed": ("verifying", "ineligible"),
    "merged": ("done",),
    "done": (),
    "escalated": (),
}
FINAL = ("merged", "done")
STICKY = FINAL + ("escalated",)
FORBIDDEN_TOP = ("version", "automation_enabled", "linear_workspace", "reviewed_master_commits")
REGISTRY_PATH = "config/registry.json"
# A person's PR with this label is theirs to merge; governance review skips it.
OWNER_MERGE_LABEL = "owner-merge"
KINDS = ("governance_review", "dependency_review")
RENOVATE_BRANCH = "renovate/"
# GitHub's own committer account for commits an App creates through the API.
GITHUB_COMMITTER = "web-flow"
MAX_PR_COMMITS = 250  # GitHub lists no more than this for one PR
MAX_PR_FILES = 3000  # nor more files than this

# What one scan read about a PR, with the registered policy it is judged by.
_Reading = collections.namedtuple("_Reading", (
    "repo_id repo block checks pull files base_sha merge_base_sha head_registry merge_base_registry commits"))


def review_kind(repo):
    """The review block a repository registers, or None; governance and dependency review never mix."""
    found = [kind for kind in KINDS if repo.get(kind)]
    if len(found) > 1:
        raise ContractError("A repository cannot register both " + " and ".join(KINDS))
    return found[0] if found else None


def enabled_for(repo, kind):
    return (repo.get(kind) or {}).get("enabled") is True


def merge_attempted(record):
    """Whether a merge request may have reached GitHub; only a read-back may then settle the record."""
    return str((record.get("merge_steps") or {}).get("intent") or "").startswith("merge:")


def _kept_when_closed(record, merged):
    """Whether a closed PR leaves its record alone: closed before, or a merge still to be read back."""
    return record.get("phase") == "closed" or bool(
        merged and (record.get("phase") == "awaiting_merge" or record.get("merge_steps")))


def git_run(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


class Checkout:
    """The Home Repo checkout behind the governance seam: proves clean tracked files and own registry."""

    def __init__(self, root, registry_path=None, git_runner=git_run):
        self.root = Path(root)
        self.registry_path = Path(registry_path) if registry_path is not None else self.root / REGISTRY_PATH
        self.git_runner = git_runner

    def git(self, *args):
        return self.git_runner(self.root, *args)

    def head(self, command):
        """HEAD of this clean checkout when its own config/registry.json is in use."""
        if self.registry_path.resolve() != (self.root / REGISTRY_PATH).resolve():
            raise ContractError(command + " requires the checkout's " + REGISTRY_PATH)
        status = self.git("status", "--porcelain", "--untracked-files=no")
        if status.returncode or status.stdout.strip():
            raise ContractError(command + " requires a clean checkout")
        head = self.git("rev-parse", "HEAD")
        if head.returncode:
            raise ContractError(command + " cannot read checkout HEAD")
        return head.stdout.strip()

    def read_registry(self):
        return json.loads(self.registry_path.read_text())


def _is_text(value):
    return isinstance(value, str) and bool(value)


def _is_author(value):
    return isinstance(value, dict) and _is_text(value.get("login")) and _is_text(value.get("type"))


def _listed(block, field, label):
    """The non-empty list a review block must hold in `field`."""
    value = block.get(field)
    if not isinstance(value, list) or not value:
        raise ContractError(label + " needs " + field)
    return value


def _enabled_block(repo, repo_id):
    """The review a repository registers, as (kind, name for messages, enabled block)."""
    if not repo:
        raise ContractError("Repository " + repo_id + " is not registered")
    kind = review_kind(repo)
    if not kind:
        raise ContractError("Repository " + repo_id + " has no governance_review or dependency_review block")
    block, name = repo[kind], kind.split("_")[0].capitalize()
    if not isinstance(block, dict):
        raise ContractError(name + " block for " + repo_id + " is not an object")
    if block.get("enabled") is not True:
        raise ContractError(name + " review is disabled for " + repo_id)
    return kind, name, block


def policy(registry, repo_id):
    """Return the enabled, well-formed review block or raise a specific refusal."""
    repo = (registry.get("repositories") or {}).get(repo_id)
    kind, name, block = _enabled_block(repo, repo_id)
    label = name + " block for " + repo_id
    authors = _listed(block, "authors", label)
    if not all(_is_author(author) for author in authors):
        raise ContractError(name + " author for " + repo_id + " needs login and type")
    for path in _listed(block, "allowed_paths", label):
        try:
            safe_path(path)
        except ContractError as exc:
            raise ContractError(name + " allowed path for " + repo_id + " is invalid: " + str(exc)) from None
    if kind == "dependency_review":
        if any(author["type"] != "Bot" for author in authors):
            raise ContractError(name + " author for " + repo_id + " must be a Bot")
    elif not all(_is_text(field) for field in _listed(block, "registry_fields", label)):
        raise ContractError(label + " needs registry_fields")
    known = repo.get("checks") or {}
    for check_id in _listed(block, "checks", label):
        if check_id not in known:
            raise ContractError(name + " check " + str(check_id) + " is not registered for " + repo_id)
    return block


def _is_whole(items, declared, limit):
    """Whether a provider list has every item its PR declares; at `limit` GitHub may have cut it."""
    return (isinstance(declared, int) and not isinstance(declared, bool)
            and declared < limit and declared == len(items))


def _entry_paths(item):
    """The path strings of one REST file object; a rename has both names."""
    if not isinstance(item, dict):
        raise ProviderError("Malformed PR file list")
    paths = [item.get("filename")]
    if item.get("previous_filename") is not None:
        paths.append(item["previous_filename"])
    if not all(_is_text(path) for path in paths):
        raise ProviderError("Malformed PR file list")
    return paths


def changed_paths(pull, rest_files):
    """Normalize REST file objects to path strings; renames include both names."""
    if not isinstance(rest_files, list):
        raise ProviderError("Malformed PR file list")
    paths = [path for item in rest_files for path in _entry_paths(item)]
    if not _is_whole(rest_files, pull.changed_files, MAX_PR_FILES):
        raise ProviderError("Incomplete PR file list")
    return paths


def pr_commits(pull, commits):
    """The PR's whole commit list ending at its head, or raise: a partial list could hide a person's commit."""
    readable = isinstance(commits, list) and commits and all(isinstance(item, dict) for item in commits)
    if (not readable or not _is_whole(commits, pull.commits, MAX_PR_COMMITS)
            or commits[-1].get("sha") != pull.head_sha):
        raise ProviderError("Incomplete PR commit list")
    return commits


def foreign_commit(commits, authors):
    """The first commit GitHub does not prove one of `authors` made, or None.

    An author name can be forged; GitHub signs only what an App or a person created through it, so a
    commit counts only with the Bot as author, GitHub as committer and a verified signature."""
    for item in commits:
        author, committer = item.get("author") or {}, item.get("committer") or {}
        verification = (item.get("commit") or {}).get("verification") or {}
        if ((author.get("login"), author.get("type")) not in authors
                or committer.get("login") != GITHUB_COMMITTER or verification.get("verified") is not True):
            return str(item.get("sha"))
    return None


def _entry_changes(repo, old, new, fields):
    """The allowed field changes of one repository's registry entry."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        raise ContractError("Registry entry for " + repo + " must be a JSON object")
    changed = [key for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)]
    for key in changed:
        if key in KINDS or key not in fields:
            raise ContractError("Registry change to " + repo + "." + key + " needs a human merge")
    return [{"repo": repo, "field": key, "before": old.get(key), "after": new.get(key)} for key in changed]


def registry_changes(base, head, fields):
    """Return deterministic allowed registry field changes; refuse everything else."""
    if not isinstance(base, dict) or not isinstance(head, dict):
        raise ContractError("Head registry is not a JSON object")
    for key in sorted((set(base) | set(head)) - {"repositories"}):
        if base.get(key) != head.get(key):
            raise ContractError("Registry change to " + key + " needs a human merge")
    old_repos = base.get("repositories")
    new_repos = head.get("repositories")
    if not isinstance(old_repos, dict) or not isinstance(new_repos, dict):
        raise ContractError("Registry repositories must be a JSON object")
    for verb, repos in (("added", set(new_repos) - set(old_repos)), ("removed", set(old_repos) - set(new_repos))):
        if repos:
            raise ContractError("Registry " + verb + " repository " + min(repos) + "; needs a human merge")
    return [change for repo in sorted(old_repos)
            for change in _entry_changes(repo, old_repos[repo], new_repos[repo], fields)]


def criteria(changed_files, changes, check_ids):
    """Deterministic acceptance criteria for the independent (Antigravity) governance review."""
    values = [
        "Changed files stay within the governance allowed paths: " + ", ".join(sorted(changed_files)),
        "Trusted-base checks pass at the exact head: " + ", ".join(sorted(check_ids)),
    ]
    for change in changes:
        repo, field = change["repo"], change["field"]
        if field == "checks":
            text = ("Check argv change for " + repo + " runs only that repository's own tooling,"
                    " with no credentials and no network writes beyond package install")
        elif field == "allowed_scope":
            text = ("Scope change for " + repo + " is justified, minimal and keeps instructions,"
                    " credentials and CI out of scope")
        else:
            text = "Registry change to " + repo + "." + field + " is justified and consistent"
        suffix = json.dumps({"before": change["before"], "after": change["after"]}, sort_keys=True)
        values.append(text + ": " + suffix[:300])
    if changes:
        values.append("Documentation matches the registry change")
    return sorted(values)


def dependency_criteria(changed_files, check_ids):
    """Deterministic acceptance criteria for the independent review of a Renovate PR."""
    return sorted([
        "Changed files stay within the dependency allowed paths: " + ", ".join(sorted(changed_files)),
        "Trusted-base checks pass at the exact head: " + ", ".join(sorted(check_ids)),
        "Every change is a dependency version or lockfile update: no script, tool setting or other field changes",
        "Lockfile entries match the manifest, keep integrity hashes and add no new registry, git, URL or file source",
        "The release notes, read as data, name no breaking change that affects how this repository uses the dependency",
    ])


def _pull_refusal(repo, pull, authors):
    """Why this PR itself is not eligible, or None."""
    if OWNER_MERGE_LABEL in pull.labels:
        return "Owner merges this PR"
    if pull.draft:
        return "Draft PR"
    if pull.base_ref != github_app.base_branch(repo):
        return "Base ref is not the registered base branch"
    if pull.head_repo != github.repo_name(repo["url"]):
        return "Fork PRs are not eligible"
    if tuple(pull.author) not in authors:
        return "Author not allowed"
    slug = ((repo.get("github_apps") or {}).get("merge") or {}).get("slug")
    if slug and pull.author.login == slug + "[bot]":
        return "The merge App cannot author a governance PR"
    return None


def _renovate_refusal(pull, commits, authors):
    """Why a dependency PR is not proven to be Renovate's own work, or None."""
    if not str(pull.head_ref).startswith(RENOVATE_BRANCH):
        return "Head branch is not a Renovate branch"
    foreign = foreign_commit(commits, authors)
    return "Commit " + foreign + " is not proven to be Renovate's" if foreign else None


def _path_refusal(files, allowed_paths, name):
    """Why a changed file is not allowed, or None."""
    for path in files:
        try:
            allowed = within(path, allowed_paths)
        except ContractError as exc:
            return str(exc)
        if not allowed:
            return "Changed file is outside the " + name + " allowed paths: " + path
    return None


def _is_exactly(found, expected):
    """Whether `found` names every expected item once and nothing else."""
    return len(found) == len(set(found)) and set(found) == set(expected)


def _check_evidence(key, record, result):
    """Refuse a verification that does not cover exactly this record at its head and base."""
    if result["key"] != key:
        raise ContractError("Verification key differs from the record")
    if result["head_sha"] != record["head_sha"] or result["base_sha"] != record["base_sha"]:
        raise ContractError("Verification head or base is stale")
    if not _is_exactly([item["criterion"] for item in result["acceptance_evidence"]], record["criteria"]):
        raise ContractError("Every governance criterion needs evidence")
    if not _is_exactly([item["id"] for item in result["checks"]], record["checks"]):
        raise ContractError("Governance check set differs")
    if any(item["commit"] != record["head_sha"] for item in result["checks"]):
        raise ContractError("Checks must run against the exact head")


def _check_verdict(result):
    """Refuse a verdict that its own evidence and corrections contradict."""
    passed = all(item["passed"] for item in result["acceptance_evidence"] + result["checks"])
    if result["verdict"] == "pass" and (not passed or result["corrections"]):
        raise ContractError("Passing verdict conflicts with evidence")
    if result["verdict"] == "changes" and not result["corrections"]:
        raise ContractError("Change verdict needs actionable corrections")


class _GovernanceMergeHooks:
    """Governance record state for the shared merge routine (merging.run)."""

    def __init__(self, engine, record, app, reads, branch):
        self.engine, self.app, self.reads, self.branch = engine, app, reads, branch
        self.key, self.head, self.number = record["key"], record["head_sha"], record["number"]
        self.base_sha = record["base_sha"]

    def _moved(self, reason):
        self.engine._reset(self.key, self.head)
        raise ContractError(reason)

    def _check_base(self):
        if self.reads.base_tip(self.branch) != self.base_sha:
            self._moved("PR base moved; verify again")

    def guard(self, pull):
        if pull.head_sha != self.head:
            self._moved("PR head moved; verify again")
        if pull.base_ref != self.branch:
            self._moved("PR target branch moved; scan and verify again")
        self._check_base()

    @contextmanager
    def authorize(self):
        """Read the PR again right before one provider write, which happens inside the leased transaction."""
        pull = self.app.reads.pull(self.number)
        if pull.head_sha != self.head or pull.base_ref != self.branch:
            self._moved("PR head or target branch moved; scan and verify again")
        if self.app.reads.reviews(self.number).veto:
            self.stop("A human requested changes")
            raise ContractError("A human requested changes; escalate instead of merging")
        self._check_base()
        with self.engine.store.transaction() as db:
            record = self.engine._load(db, self.key)
            if not record or record["head_sha"] != self.head or record["phase"] != "awaiting_merge":
                raise ContractError("Governance authorization changed before provider write")
            yield

    def intent(self, step):
        self.engine._intent(self.key, self.head, step)

    def step(self, name, value):
        self.engine._step(self.key, self.head, name, value)

    def stop(self, reason):
        self.engine._mutate(self.key, self.head, {"phase": "escalated", "reason": reason})

    def wait(self, reason):
        self.engine._step(self.key, self.head, "waiting", reason)


class Governance:
    """Dedicated pr_reviews records; the store refuses every write without the live turn `lease`."""

    def __init__(self, store, registry, clock=time.time, lease=None, checkout=None):
        # Its own store: a check set on the caller's would also fence that caller's lease clean-up.
        self.store, self.registry, self.clock, self.checkout = Store(store.path), registry, clock, checkout
        self.store.authorize = lambda db: TurnLease(self.store, clock).require(db, lease)

    def _require_checkout(self, command):
        if self.checkout is None:
            raise ContractError(command + " requires a checkout")
        return self.checkout.head(command)

    def _enabled(self, kind):
        """The repositories with an enabled `kind` block, as (id, entry) pairs."""
        return [(repo_id, repo) for repo_id, repo in self.registry["repositories"].items() if enabled_for(repo, kind)]

    def _trusted_checkout(self, get, checkout_head):
        """Prove that `checkout_head` matches every governance repository's remote base-branch tip."""
        governed = self._enabled("governance_review")
        if not governed:
            raise ContractError("No governance repository proves the trusted checkout is current")
        for repo_id, repo in governed:
            if github.RepoReads(repo["url"], get).base_tip(github_app.base_branch(repo)) != checkout_head:
                raise ContractError("Trusted checkout is not the base branch tip of " + repo_id
                                    + "; run review-refresh first")
        return checkout_head

    def _load(self, db, key):
        row = db.execute("SELECT data FROM pr_reviews WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _save(self, db, record):
        """The only write of a record, so no phase change can bypass TRANSITIONS."""
        stored, after = self._load(db, record["key"]), record["phase"]
        before = stored["phase"] if stored else None
        if after != before and after not in TRANSITIONS.get(before, ()):
            raise ContractError("Illegal governance phase change: " + str(before) + " -> " + str(after))
        db.execute("INSERT OR REPLACE INTO pr_reviews VALUES(?,?)", (record["key"], json.dumps(record)))

    def _check_lease(self):
        with self.store.transaction():
            pass  # opening a write transaction is the check

    def _snapshot(self, repo_id, block):
        checks = self.registry["repositories"][repo_id]["checks"]
        return {check_id: copy.deepcopy(checks[check_id]) for check_id in block["checks"]}

    def _new_record(self, reading, old, phase, reason, changes):
        pull, block, base_sha, old = reading.pull, reading.block, reading.base_sha, old or {}
        head = pull.head_sha
        names = sorted(reading.files)
        kind = review_kind(reading.repo)
        history = list(old.get("history") or [])
        if not history or history[-1].get("head_sha") != head:
            history.append({"head_sha": head, "base_sha": base_sha, "at": self.clock()})
        elif history[-1].get("base_sha") != base_sha:
            history[-1] = dict(history[-1], base_sha=base_sha)
        return {
            "key": reading.repo_id + "#" + str(pull.number), "kind": kind, "repo": reading.repo_id,
            "number": pull.number,
            "url": pull.url,
            "author": pull.author.login,
            "base_sha": base_sha, "head_sha": head, "merge_base_sha": reading.merge_base_sha, "files": names,
            "changes": changes,
            "criteria": (dependency_criteria(names, block["checks"]) if kind == "dependency_review"
                         else criteria(names, changes, block["checks"])),
            "checks": reading.checks, "policy_digest": digest(block), "phase": phase,
            "verification": None,
            "changes_verdicts": old.get("changes_verdicts", 0),
            "merge_steps": {}, "merge_receipt": None, "completion": None, "reason": reason,
            "closed_at": None, "closed_state": None,
            "history": history,
        }

    def _eligibility(self, reading):
        """(refusal, None) or (None, registry changes) for an open PR."""
        block, pull = reading.block, reading.pull
        dependency = review_kind(reading.repo) == "dependency_review"
        authors = [(a["login"], a["type"]) for a in block["authors"]]
        reason = _pull_refusal(reading.repo, pull, authors)
        if not reason and dependency:
            reason = _renovate_refusal(pull, reading.commits, authors)
        reason = reason or _path_refusal(reading.files, block["allowed_paths"],
                                         "dependency" if dependency else "governance")
        if reason:
            return reason, None
        if dependency or REGISTRY_PATH not in reading.files:
            return None, []
        try:
            return None, self._current_changes(reading)
        except ContractError as exc:
            return str(exc), None

    def _current_changes(self, reading):
        """The PR's registry changes since its merge base; refuse one the trusted base changed meanwhile."""
        if reading.head_registry is None:
            raise ContractError("Head registry unavailable")
        if reading.merge_base_registry is None:
            raise ContractError("Merge-base registry unavailable")
        changes = registry_changes(reading.merge_base_registry, reading.head_registry,
                                   reading.block["registry_fields"])
        for change in changes:
            current = self.registry["repositories"].get(change["repo"])
            if not isinstance(current, dict) or current.get(change["field"]) != change["before"]:
                raise ContractError("Registry change to " + change["repo"] + "." + change["field"]
                                    + " conflicts with base changes since the PR branched; rebase and resubmit")
            change["before"] = current.get(change["field"])
        return changes

    def _observe_escalated(self, db, record, pull, base_sha):
        if pull.state == "closed":
            # The person merged or closed the escalated PR: record that once so
            # review-scan stops reading it, and leave head and base as they were.
            if not record.get("closed_at"):
                record["closed_at"] = self.clock()
                record["closed_state"] = "merged" if pull.merged else "closed"
                self._save(db, record)
            return
        if record.get("closed_at"):
            record["closed_at"] = record["closed_state"] = None
            self._save(db, record)
        head = pull.head_sha
        history = list(record.get("history") or [])
        if not history or history[-1].get("head_sha") != head:
            record["history"] = history + [{"head_sha": head, "base_sha": base_sha,
                                            "at": self.clock()}]
            self._save(db, record)
        elif history[-1].get("base_sha") != base_sha:
            history[-1]["base_sha"] = base_sha
            record["history"] = history
            record["base_sha"] = base_sha
            self._save(db, record)

    def intake(self, repo_id, pull, files, base_sha, head_registry=None,
               merge_base_registry=None, merge_base_sha=None, commits=None):
        """Record eligibility and the trusted-base policy snapshot, or refuse to record."""
        if not isinstance(files, list) or not all(isinstance(path, str) and path for path in files):
            raise ContractError("Governance intake requires a list of changed paths")
        block = policy(self.registry, repo_id)
        repo = self.registry["repositories"][repo_id]
        if review_kind(repo) == "dependency_review" and not commits:
            raise ContractError("Dependency intake requires the PR's commits")
        reading = _Reading(repo_id, repo, block, self._snapshot(repo_id, block), pull, files, base_sha,
                           merge_base_sha, head_registry, merge_base_registry, commits)
        with self.store.transaction() as db:
            old = self._load(db, repo_id + "#" + str(pull.number))
            if old and old["phase"] in STICKY:
                if old["phase"] == "escalated":
                    self._observe_escalated(db, old, pull, base_sha)
                return old
            closed = pull.state == "closed"
            record = self._closed_record(reading, old) if closed else self._open_record(reading, old)
            if record is not old:
                self._save(db, record)
            return record

    def _closed_record(self, reading, old):
        """The record of a closed PR; `old` itself when it must stay as it is."""
        before, merged = old or {}, reading.pull.merged
        reason, state = (("Merged outside the governance path", "merged") if merged else ("PR is closed", "closed"))
        if before.get("phase") == "ineligible":
            record = copy.deepcopy(old)
        elif _kept_when_closed(before, merged):
            return old
        else:
            record = self._new_record(reading, old, "closed", reason, before.get("changes") or [])
            if old:
                for name in ("verification", "merge_steps", "merge_receipt", "completion"):
                    record[name] = copy.deepcopy(old.get(name))
        record.update(closed_at=self.clock(), closed_state=state)
        return record

    def _open_record(self, reading, old):
        """The record of an open PR; `old` itself when its head and base are already under review."""
        reason, changes = self._eligibility(reading)
        if reason:
            return self._new_record(reading, old, "ineligible", reason, [])
        if (old and old["head_sha"] == reading.pull.head_sha and old["base_sha"] == reading.base_sha
                and old["phase"] not in ("ineligible", "closed")):
            return old
        return self._new_record(reading, old, "verifying", None, changes)

    def verify(self, key, result):
        """Record the verifier's evidence; a second changes verdict escalates the record.

        Renovate cannot act on corrections, so for its PRs the first one already goes to a person."""
        validate("governance-verification", result)
        with self.store.transaction() as db:
            record = self._load(db, key)
            if not record:
                raise ContractError("Unknown governance record")
            # "changes_requested" stays open so a second verdict can reach the two-attempt cap.
            if record["phase"] in ("awaiting_merge", "changes_requested") and record.get("verification") == result:
                return record
            if record["phase"] not in ("verifying", "changes_requested"):
                raise ContractError("Governance record is not being verified")
            _check_evidence(key, record, result)
            _check_verdict(result)
            record["verification"] = result
            if result["verdict"] == "pass":
                record["phase"] = "awaiting_merge"
            else:
                record["changes_verdicts"] = record.get("changes_verdicts", 0) + 1
                limit = 1 if record.get("kind") == "dependency_review" else 2
                record["phase"] = ("escalated" if record["changes_verdicts"] >= limit
                                   else "changes_requested")
            self._save(db, record)
            return record

    def _step(self, key, head, step, value):
        with self.store.transaction() as db:
            record = self._load(db, key)
            if not record or record["head_sha"] != head:
                raise ContractError("Governance record head moved")
            steps = record.setdefault("merge_steps", {})
            steps[step] = value
            if step == "merged":
                steps.pop("waiting", None)  # an earlier wait was resolved before this merge
            self._save(db, record)

    def _intent(self, key, head, step):
        with self.store.transaction() as db:
            record = self._load(db, key)
            if not record or record["head_sha"] != head:
                raise ContractError("Governance record head moved")
            if record["phase"] != "awaiting_merge":
                raise ContractError("Governance record is not awaiting merge")
            record.setdefault("merge_steps", {})["intent"] = step + ":" + head
            self._save(db, record)

    def _mutate(self, key, head, updates):
        with self.store.transaction() as db:
            record = self._load(db, key)
            if not record or record["head_sha"] != head:
                raise ContractError("Governance record head moved")
            record.update(updates)
            self._save(db, record)

    def _reset(self, key, head):
        self._mutate(key, head, {"phase": "verifying", "verification": None, "merge_steps": {}})

    def _reconcile(self, record, repo, get):
        """Store the receipt of a merge GitHub confirms at the record's head."""
        key, head = record["key"], record["head_sha"]
        receipt = github.confirm(github.RepoReads(repo.get("url"), get), record["url"], head,
                                 repo.get("merge_identity"))
        with self.store.transaction() as db:
            record = self._load(db, key)
            if not record or record["head_sha"] != head:
                raise ContractError("Governance record head moved")
            record["merge_receipt"] = receipt
            record["phase"] = "merged"
            self._save(db, record)
            return record

    def _recover_or_refuse(self, record, repo, get, refusal):
        """Read back a merge GitHub already made; if none happened, raise the original refusal."""
        try:
            return self._reconcile(record, repo, get)
        except ContractError as exc:
            raise ContractError(str(refusal) + "; no merge to recover: " + str(exc)) from None

    def _require_live_gates(self, repo):
        blockers = github_app.problems(repo)
        if not self.registry.get("automation_enabled") or not repo.get("merge_gate_audited") or blockers:
            raise ContractError("Live governance merge is not enabled: "
                                + "; ".join(blockers or ["activation gates"]))

    def _withdraw_outdated(self, key):
        """Withdraw an unmerged approval given under an older policy; only a trusted checkout may."""
        with self.store.transaction() as db:
            current = self._load(db, key)
            if current and current["phase"] == "awaiting_merge" and not merge_attempted(current):
                current.update(phase="ineligible", verification=None, merge_steps={},
                               reason="Review policy changed since verification; scan again")
                self._save(db, current)

    def _verified_record(self, key):
        with self.store.transaction() as db:
            record = self._load(db, key)
            verification = record.get("verification") or {}
            if verification.get("verdict") != "pass" or verification.get("head_sha") != record["head_sha"]:
                raise ContractError("Passing governance verification of the head is required")
            return record

    def merge(self, key, app, get, clock=time.monotonic, sleep=time.sleep):
        """Check, approve and merge the exact verified head as the registered Codex App.

        Returns the merged record, or {"waiting": True, "reason": ...} when checks had not
        settled; the next coordinator turn reruns it.
        """
        with self.store.transaction(write=False) as db:
            record = self._load(db, key)
        if not record:
            raise ContractError("Unknown governance record")
        if record["phase"] != "awaiting_merge":
            raise ContractError("Governance record is not awaiting merge")
        repo = self.registry["repositories"].get(record["repo"]) or {}
        attempted = merge_attempted(record)
        try:
            block = policy(self.registry, record["repo"])
        except ContractError as refusal:
            # Without review authority only a read-back is left: a merge GitHub already made keeps its receipt.
            return self._recover_or_refuse(record, repo, get, refusal)
        changed = digest(block) != record.get("policy_digest")
        if changed and attempted:
            # A merge request may have reached GitHub: only read it back, never write again.
            return self._recover_or_refuse(record, repo, get, "Review policy changed since verification")
        self._require_live_gates(repo)
        checkout_head = self._require_checkout("review-merge")
        # A stale checkout could still hold a policy that the owner has since narrowed.
        try:
            self._trusted_checkout(get, checkout_head)
        except ContractError as refusal:
            if not attempted:
                raise
            # A finished governance merge moves base_tip ahead of HEAD before review-refresh can run.
            return self._recover_or_refuse(record, repo, get, refusal)
        if changed:
            self._withdraw_outdated(key)
            raise ContractError("Review policy changed since verification; scan and verify again")
        record = self._verified_record(key)
        verification, head = record["verification"], record["head_sha"]
        app = app(repo) if callable(app) else app
        reads = github.RepoReads(repo.get("url"), get)
        author = verification["author"]
        summary = author.capitalize() + " verified " + head + " for " + key + ". " + verification["diff_evidence"]
        hooks = _GovernanceMergeHooks(self, record, app, reads, github_app.base_branch(repo))
        result = merging.run(app, reads, hooks, number=record["number"], head=head,
                             identity=repo.get("merge_identity"), author=author, summary=summary,
                             clock=clock, sleep=sleep)
        if result["outcome"] == "waiting":
            return {"waiting": True, "reason": result["reason"]}
        self._step(key, head, "merged", head)
        return self._reconcile(record, repo, get)

    def recover(self, key, get):
        """Read back a merge GitHub already made, without any review authority: never a provider write.

        `github.confirm` refuses unless the registered merge App approved and merged the recorded head."""
        with self.store.transaction() as db:
            record = self._load(db, key)
            if not record or record["phase"] != "awaiting_merge":
                raise ContractError("Only a record awaiting merge can be recovered")
        repo = self.registry["repositories"].get(record["repo"]) or {}
        return self._reconcile(record, repo, get)

    def withdraw(self, key, head, reason):
        """End an unmerged approval: the record leaves the open reviews and its PR is left to a person."""
        self._mutate(key, head, {"phase": "ineligible", "reason": reason, "verification": None,
                                 "merge_steps": {}})

    def confirm(self, key, evidence, trees=None):
        """Record Claude's final acceptance of the provider-merged commit.

        `trees` comes from the CLI's own Git read, never from the evidence file."""
        validate("governance-completion", evidence)
        with self.store.transaction() as db:
            record = self._load(db, key)
            if not record:
                raise ContractError("Unknown governance record")
            if record["phase"] != "merged":
                raise ContractError("Governance record is not merged")
            if evidence["key"] != key:
                raise ContractError("Completion key differs from the record")
            receipt = record.get("merge_receipt")
            if not receipt:
                raise ContractError("Provider merge receipt is required")
            if (evidence["accepted_commit"] != record["head_sha"]
                    or evidence["accepted_commit"] != receipt["accepted_commit"]):
                raise ContractError("Accepted commit does not match the head")
            if evidence["merged_commit"] != receipt["merged_commit"]:
                raise ContractError("Merged commit does not match the provider receipt")
            if evidence["merger"] != receipt.get("merger"):
                raise ContractError("Completion merger does not match the provider receipt")
            stored = (record.get("verification") or {}).get("checks")
            reused = evidence_checks.merged_checks(evidence, record["checks"], stored, trees)
            record["completion"] = dict(evidence, checks_reused=reused) if reused else evidence
            record["phase"] = "done"
            self._save(db, record)
            return record

    def get(self, key):
        with self.store.transaction(write=False) as db:
            return self._load(db, key)

    def list(self):
        with self.store.transaction(write=False) as db:
            rows = db.execute("SELECT data FROM pr_reviews ORDER BY key").fetchall()
        return [json.loads(row[0]) for row in rows]

    def refresh(self):
        """Fast-forward the checkout only to a recorded governance merge commit."""
        self._check_lease()
        head_sha = self._require_checkout("review-refresh")
        enabled = self._enabled("governance_review")
        if not enabled:
            return {"refreshed": False}
        branch = self.checkout.git("rev-parse", "--abbrev-ref", "HEAD")
        base = branch.stdout.strip() if branch.returncode == 0 else ""
        bases = {github_app.base_branch(repo) for _, repo in enabled}
        if base not in bases:
            raise ContractError("Checkout is not on a governance base branch")
        fetch = self.checkout.git("fetch", "origin", base)
        if fetch.returncode:
            raise ContractError("review-refresh could not fetch origin")
        remote = self.checkout.git("rev-parse", "origin/" + base)
        if remote.returncode:
            raise ContractError("review-refresh could not read commits")
        remote_sha = remote.stdout.strip()
        if remote_sha == head_sha:
            return {"refreshed": False}
        with self.store.transaction() as db:
            rows = db.execute("SELECT data FROM pr_reviews").fetchall()
            records = [json.loads(row[0]) for row in rows]
        recorded = any(
            record.get("phase") in ("merged", "done")
            and (record.get("merge_receipt") or {}).get("merged_commit") == remote_sha
            for record in records
        )
        if not recorded:
            raise ContractError("Base branch moved outside the governance path;"
                                " a person must update the checkout")
        ancestry = self.checkout.git("merge-base", "--is-ancestor", head_sha, remote_sha)
        if ancestry.returncode:
            raise ContractError("Base branch moved outside the governance path;"
                                " a person must update the checkout")
        self._check_lease()
        merged = self.checkout.git("merge", "--ff-only", remote_sha)
        if merged.returncode:
            raise ContractError("review-refresh could not fast-forward the checkout")
        self.registry = self.checkout.read_registry()
        return {"refreshed": True, "commit": remote_sha}

    def scan(self, get):
        """Scan every repository with an enabled review block.

        Governance repositories come first: their tip must be this checkout, which is what makes its
        registry trusted. A product repository has its own tip, so it relies on that proof."""
        head = self._require_checkout("review-scan")
        results = []
        governed, products = self._enabled("governance_review"), self._enabled("dependency_review")
        for repo_id, repo in governed:
            policy(self.registry, repo_id)
            reads = github.RepoReads(repo["url"], get)
            tip = reads.base_tip(github_app.base_branch(repo))
            if tip != head:
                raise ContractError("Checkout HEAD is not the base branch tip for " + repo_id)
            results += _scan_repository(self, reads, repo_id, repo, tip)
        if products and not governed:
            raise ContractError("Dependency review needs a governance repository that proves the registry is trusted")
        if governed:  # only a registry proven current may withdraw
            results += self._withdraw_disabled()
        for repo_id, repo in products:
            policy(self.registry, repo_id)
            try:
                reads = github.RepoReads(repo["url"], get)
                tip = reads.base_tip(github_app.base_branch(repo))
                results += _scan_repository(self, reads, repo_id, repo, tip)
            except SCAN_ERRORS as exc:
                results.append({"repo": repo_id, "number": None, "retry": True, "error": str(exc)})
        return {"records": results}

    def _withdraw_disabled(self):
        """Withdraw open reviews whose block was turned off: no longer scanned, they would stay open forever."""
        withdrawn = []
        for record in self.list():
            repo = self.registry["repositories"].get(record["repo"]) or {}
            if (record["phase"] in ("verifying", "changes_requested", "awaiting_merge")
                    and not any(enabled_for(repo, kind) for kind in KINDS) and not merge_attempted(record)):
                self.withdraw(record["key"], record["head_sha"], "Review block disabled; approval withdrawn")
                withdrawn.append(self.get(record["key"]))
        return withdrawn

    def _save_gap(self, status):
        with self.store.transaction() as db:
            db.execute("INSERT OR REPLACE INTO scan_state(repo, data) VALUES(?,?)",
                       (status["repo"], json.dumps(status)))

    def gaps(self, get):
        """Record how far the checkout is behind each governance repo without touching records."""
        head = self._require_checkout("review-gap")
        statuses = []
        enabled = self._enabled("governance_review")
        with self.store.transaction() as db:
            if enabled:
                marks = ",".join("?" for _ in enabled)
                db.execute("DELETE FROM scan_state WHERE repo NOT IN (" + marks + ")",
                           [repo_id for repo_id, _ in enabled])
            else:
                db.execute("DELETE FROM scan_state")
        for repo_id, repo in enabled:
            self._save_gap({"repo": repo_id, "head": head, "checked_at": self.clock(),
                            "current": False, "error": "scan did not complete"})
            try:
                policy(self.registry, repo_id)
                reads = github.RepoReads(repo["url"], get)
                tip = reads.base_tip(github_app.base_branch(repo))
                if tip == head:
                    status = {"repo": repo_id, "head": head, "tip": tip,
                              "checked_at": self.clock(), "current": True}
                else:
                    status = _gap_status(self, reads, repo_id, head, tip)
            except Exception as exc:
                status = {"repo": repo_id, "head": head, "checked_at": self.clock(),
                          "current": False, "error": str(exc)}
            statuses.append(status)
            self._save_gap(status)
        return {"gaps": statuses}


def _registry_at(reads, ref):
    try:
        return json.loads(reads.content(REGISTRY_PATH, ref))
    except ValueError:
        raise ProviderError("Registry at " + ref + " is not valid JSON") from None


def _scan_pull(engine, reads, repo_id, repo, number, tip):
    """Read one PR and record it; None for a product repository's PR that is not Renovate's."""
    full = reads.pull(number)
    dependency = review_kind(repo) == "dependency_review"
    if dependency and not engine.get(repo_id + "#" + str(number)):
        # Task and people's PRs in a product repository have their own path: no record for them.
        if not any((a["login"], a["type"]) == tuple(full.author) for a in repo["dependency_review"]["authors"]):
            return None
    paths = changed_paths(full, reads.files(number))
    merge_base_sha = reads.merge_base(tip, full.head_sha)
    inputs = {"merge_base_sha": merge_base_sha}
    if dependency:
        inputs["commits"] = pr_commits(full, reads.commits(number))
    elif REGISTRY_PATH in paths:
        inputs["head_registry"] = _registry_at(reads, full.head_sha)
        inputs["merge_base_registry"] = _registry_at(reads, merge_base_sha)
    return engine.intake(repo_id, full, paths, tip, **inputs)


SCAN_ERRORS = (ProviderError, ContractError, KeyError, TypeError, AttributeError, IndexError)


def _scan_repository(engine, reads, repo_id, repo, tip):
    """Scan one repository's open PRs and its open records; one bad PR never stops the scan."""
    results, numbers = [], set()

    def add(number):
        try:
            if number is None:
                raise ProviderError("Malformed pull request")
            record = _scan_pull(engine, reads, repo_id, repo, number, tip)
            if record:
                results.append(record)
        except SCAN_ERRORS as exc:
            results.append({"repo": repo_id, "number": number, "retry": True, "error": str(exc)})

    for number in reads.open_pull_numbers():
        numbers.add(number)
        add(number)
    for record in engine.list():
        if (record["repo"] == repo_id and record["phase"] not in FINAL + ("closed",)
                and not record.get("closed_at") and record["number"] not in numbers):
            add(record["number"])
    return results


def _by_merged_commit(records):
    """The records that hold a merge receipt, by merged commit."""
    found = {}
    for record in records:
        receipt = record.get("merge_receipt")
        commit = receipt.get("merged_commit") if isinstance(receipt, dict) else None
        if _is_text(commit):
            found[commit] = record
    return found


def _merged_commits(store, repo_id):
    """Merged commits already recorded by the review path and by Codex task merges, and this repository's
    recorded PR numbers: another repository's PR may carry the same number."""
    with store.transaction(write=False) as db:
        reviews = [json.loads(row[0]) for row in db.execute("SELECT data FROM pr_reviews")]
        tasks = [json.loads(row[0]) for row in db.execute("SELECT data FROM tasks")]
    numbers = {record.get("number") for record in reviews
               if isinstance(record.get("number"), int) and record.get("repo") == repo_id}
    return _by_merged_commit(reviews), _by_merged_commit(tasks), numbers


def _first_parents(commits, head, tip):
    """The commits from `tip` back along first parents, and whether they reach `head`."""
    by_sha = {commit.get("sha"): commit for commit in commits if isinstance(commit, dict)}
    chain, sha = [], tip
    while sha and sha != head and sha in by_sha:
        commit = by_sha.pop(sha)  # taken out, so a loop in the reply ends the walk
        chain.append(commit)
        parents = commit.get("parents")
        parent = parents[0] if isinstance(parents, list) and parents else None
        sha = parent.get("sha") if isinstance(parent, dict) else None
    return chain, sha == head


def _outside_merges(reads, commits, numbers):
    """Commits no review or task merged: PRs a person merged, and direct pushes."""
    human, direct = [], []
    for sha in commits:
        pull = next((pull for pull in reads.commit_pulls(sha) if pull.merged), None)
        if pull:
            human.append({"sha": sha, "number": pull.number, "url": pull.url,
                          "author": pull.author.login, "recorded": pull.number in numbers})
        else:
            direct.append(sha)
    return human, direct


def _registry_changed(files):
    """Whether a comparison changed the registry; None when GitHub may have cut its file list."""
    if not isinstance(files, list) or len(files) >= 300:
        return None
    return any(isinstance(item, dict) and item.get("filename") == REGISTRY_PATH for item in files)


def _gap_status(engine, reads, repo_id, head, tip):
    compare = reads.compare(head, tip)
    chain, complete = _first_parents(compare.get("commits") or [], head, tip)
    governance_merges, task_merges, numbers = _merged_commits(engine.store, repo_id)
    commits = [commit.get("sha") for commit in chain]
    human, direct = _outside_merges(
        reads, [sha for sha in commits if sha not in governance_merges and sha not in task_merges], numbers)
    registry_changed = _registry_changed(compare.get("files"))
    return {
        "repo": repo_id, "head": head, "tip": tip, "checked_at": engine.clock(),
        "current": False, "ahead_by": compare.get("ahead_by"),
        "commits": len(chain), "truncated": not complete or registry_changed is None,
        "governance_merges": sum(1 for sha in commits if sha in governance_merges),
        "task_merges": sum(1 for sha in commits if sha in task_merges),
        "human_merges": human, "direct_pushes": direct,
        "registry_changed": registry_changed,
    }
