"""GitHub reads and what they mean. No review, merge or write operations exist here.

`RepoReads` reads one repository through a `get(path)` adapter: `gh_get` (the `gh` CLI) or a
merge or PR App's installation token (`github_app.RepoApp.get`).
PR and review replies come back as fixed values (`Pull`, `Reviews`), so callers never read their JSON.
"""
import base64
import collections
import json
import re
import subprocess
import urllib.parse
from .contracts import ContractError, ProviderError

MAX_PAGES = 100
PAGE_SIZE = 100

Actor = collections.namedtuple("Actor", "login type")
Pull = collections.namedtuple("Pull", (
    "number url state merged merged_by merge_commit_sha closed_at head_sha head_ref head_repo base_ref"
    " author draft labels mergeable_state changed_files commits"))
RequiredCheck = collections.namedtuple("RequiredCheck", "context app_id")  # app_id None: any source may post it
_Run = collections.namedtuple("_Run", "id name status conclusion app_id")


def repo_name(url):
    """`owner/name` of a registered GitHub repository URL."""
    match = re.fullmatch(r"https://github.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?", str(url))
    if not match:
        raise ContractError("Only registered GitHub repositories supported by this adapter")
    return match[1]


def _actor(value):
    return Actor(value.get("login"), value.get("type")) if isinstance(value, dict) else None


def _label_names(labels):
    """The names of a PR's labels; an entry without a name is left out, and no list means no labels."""
    if not isinstance(labels, list):
        return ()
    return tuple(item["name"] for item in labels if isinstance(item, dict) and isinstance(item.get("name"), str))


def parse_pull(value):
    """One PR reply, single or list endpoint, as a `Pull`; ProviderError when it cannot be read."""
    try:
        number, state, head, base = _id(value["number"]), _text(value["state"]), value["head"], value["base"]
        head_sha, base_ref, repo = _filled(head["sha"]), _filled(base["ref"]), _or_empty(head.get("repo"))
    except (KeyError, TypeError):
        raise ProviderError("GitHub PR reply is unreadable; preserve review state") from None
    return Pull(
        number=number, url=value.get("html_url") or value.get("url"), state=state,
        merged=bool(value.get("merged") or value.get("merged_at")), merged_by=_actor(value.get("merged_by")),
        merge_commit_sha=value.get("merge_commit_sha"), closed_at=value.get("closed_at"),
        head_sha=head_sha, head_ref=head.get("ref"), head_repo=repo.get("full_name"),
        base_ref=base_ref, author=_actor(value.get("user")) or Actor(None, None),
        draft=bool(value.get("draft")), labels=_label_names(value.get("labels")),
        mergeable_state=value.get("mergeable_state"), changed_files=value.get("changed_files"),
        commits=value.get("commits"))


class RepoReads:
    """Every GitHub read of one repository, through one `get(path)` adapter; never writes."""

    def __init__(self, repository_url, get):
        self.url, self.name, self.get = repository_url, repo_name(repository_url), get

    def _repo(self, path):
        return self.get("repos/" + self.name + path)

    def _paged(self, path, key=None):
        """Every item of a list endpoint: each page until a short one, refused past MAX_PAGES pages."""
        result, page = [], 1
        separator = "&" if "?" in path else "?"
        while True:
            if page > MAX_PAGES:
                raise ProviderError("GitHub list has more than " + str(MAX_PAGES) + " pages")
            reply = self._repo(path + separator + "per_page=" + str(PAGE_SIZE) + "&page=" + str(page))
            batch = (reply.get(key) if isinstance(reply, dict) else None) if key else reply
            if not isinstance(batch, list):
                raise ProviderError("GitHub list response is not a list")
            result.extend(batch)
            if len(batch) < PAGE_SIZE:
                return result
            page += 1

    def pull(self, number):
        return parse_pull(self._repo("/pulls/" + str(number)))

    def pull_for_branch(self, branch):
        """The newest PR from `branch` in this repository, any state, or None."""
        owner = self.name.split("/", 1)[0]
        pulls = self._paged("/pulls?state=all&head=" + owner + ":" + branch)
        return parse_pull(pulls[0]) if pulls else None

    def comments(self, number):
        """The bodies of a PR's conversation comments."""
        return [(item.get("body") if isinstance(item, dict) else None) or ""
                for item in self._paged("/issues/" + str(number) + "/comments")]

    def check_passed(self, commit, name, app_id):
        """Whether App `app_id` reported check `name` as passed on exactly `commit`."""
        runs = self._paged("/commits/" + commit + "/check-runs?check_name=" + name, "check_runs")
        try:
            return any(isinstance(run, dict) and run.get("name") == name
                       and _or_empty(run.get("app")).get("id") == app_id
                       and run.get("head_sha") == commit and run.get("conclusion") == "success" for run in runs)
        except TypeError:
            raise ProviderError("GitHub check list is unreadable; preserve review state") from None

    def open_pull_numbers(self):
        """The open PRs' numbers; None for an entry without one, so the caller can retry just that PR."""
        return [item.get("number") if isinstance(item, dict) and isinstance(item.get("number"), int)
                and not isinstance(item["number"], bool) else None for item in self._paged("/pulls?state=open")]

    def reviews(self, number):
        return Reviews(self._paged("/pulls/" + str(number) + "/reviews"))

    def files(self, number):
        """The PR's changed-file entries as GitHub lists them; `governance.changed_paths` checks them."""
        return self._paged("/pulls/" + str(number) + "/files")

    def commits(self, number):
        return self._paged("/pulls/" + str(number) + "/commits")

    def pull_facts(self, number):
        """What GitHub says about one PR for a settlement record: state, merger, closer and head."""
        pull = self.pull(number)
        closed_by = None
        if pull.state == "closed":
            issue = self._repo("/issues/" + str(number))
            closer = issue.get("closed_by") if isinstance(issue, dict) else None
            closed_by = closer.get("login") if isinstance(closer, dict) else None
            if (not isinstance(issue, dict) or not isinstance(closer, (dict, type(None)))
                    or not isinstance(closed_by, (str, type(None)))):
                raise ProviderError("GitHub issue reply is unreadable; preserve review state")
        return {"state": pull.state, "merged": pull.merged, "merged_by": (pull.merged_by or Actor(None, None)).login,
                "closed_by": closed_by, "head_sha": pull.head_sha, "merge_commit_sha": pull.merge_commit_sha,
                "closed_at": pull.closed_at}

    def content(self, path, ref):
        """A file's text at `ref`."""
        value = self._repo("/contents/" + path + "?ref=" + urllib.parse.quote(ref, safe=""))
        if not isinstance(value, dict) or value.get("encoding") != "base64" or not value.get("content"):
            raise ContractError("GitHub file content is not base64")
        return base64.b64decode(value["content"]).decode("utf-8")

    def base_tip(self, branch):
        value = self._repo("/commits/" + urllib.parse.quote(branch, safe=""))
        sha = value.get("sha") if isinstance(value, dict) else None
        if not isinstance(sha, str) or not sha:
            raise ProviderError("GitHub branch commit is unreadable; preserve review state")
        return sha

    def merge_base(self, base_sha, head_sha):
        """The merge base of two commits."""
        merge = self.compare(base_sha, head_sha).get("merge_base_commit")
        sha = merge.get("sha") if isinstance(merge, dict) else None
        if (not isinstance(sha, str) or len(sha) != 40
                or any(character not in "0123456789abcdef" for character in sha)):
            raise ProviderError("Incomplete compare result")
        return sha

    def compare(self, base_sha, head_sha):
        """GitHub's comparison of two commits: commits, files and the merge base."""
        value = self._repo("/compare/" + base_sha + "..." + head_sha)
        if not isinstance(value, dict):
            raise ProviderError("Incomplete compare result")
        return value

    def commit_pulls(self, sha):
        """The PRs GitHub links to a commit."""
        value = self._repo("/commits/" + sha + "/pulls")
        if not isinstance(value, list):
            raise ProviderError("Commit pull list is not a list")
        return [parse_pull(item) for item in value]

    def checks(self, commit):
        """Pending and failed check names on the exact commit: every check run and commit status."""
        runs = self._paged("/commits/" + commit + "/check-runs", "check_runs")
        statuses = self._paged("/commits/" + commit + "/status", "statuses")
        return summarize_checks(runs, statuses)

    def required_checks(self, branch):
        """A branch's required checks, rulesets plus classic branch protection, as sorted `RequiredCheck`s.

        Classic protection lists each check twice: in `checks` with its App and in `contexts`
        without, so a name from `contexts` is unbound only when `checks` does not list it."""
        rules, branch_reply = self._repo("/rules/branches/" + branch), self._repo("/branches/" + branch)
        try:
            entries = []
            for rule in _list(rules):
                if rule.get("type") == "required_status_checks":
                    entries += [_required(item["context"], item.get("integration_id"))
                                for item in _list(rule["parameters"]["required_status_checks"])]
            protection = _or_empty(branch_reply.get("protection"))
            status_checks = _or_empty(protection.get("required_status_checks"))
            bound = [_required(item["context"], item.get("app_id")) for item in _list(status_checks.get("checks"))]
            named = [_required(context, None) for context in _list(status_checks.get("contexts"))]
            listed = {check.context for check in bound}
            entries += bound + [check for check in named if check.context not in listed]
        except (KeyError, TypeError, AttributeError):
            raise ProviderError("GitHub branch rules are unreadable; preserve review state") from None
        return sorted(set(entries), key=lambda check: (check.context, check.app_id or 0))


class Reviews:
    """A PR's reviews, judged by each reviewer's latest decision: each review replaces that
    reviewer's earlier one, except a comment or an unsubmitted (pending) review, which replace nothing."""

    def __init__(self, reviews):
        self._latest = {}
        try:
            for review in reviews:
                if review["state"] not in ("COMMENTED", "PENDING"):
                    self._latest[Actor(review["user"]["login"], review["user"]["type"])] = review
        except (KeyError, TypeError, AttributeError):
            raise ProviderError("GitHub review list is unreadable; preserve review state") from None

    def approved_by(self, identity, commit):
        """Whether `identity`'s latest decision approves exactly `commit`."""
        review = self._latest.get((identity["login"], identity["type"]))
        return bool(review) and review["state"] == "APPROVED" and review.get("commit_id") == commit

    @property
    def veto(self):
        """Whether a person's latest decision requests changes."""
        return any(reviewer.type == "User" and review["state"] == "CHANGES_REQUESTED"
                   for reviewer, review in self._latest.items())


def _or_empty(value):
    """`value`, or an empty object when GitHub sent none; TypeError for anything but an object."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TypeError("not an object")
    return value


def _list(value):
    """`value`, or an empty list when GitHub sent none; TypeError for anything but a list."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise TypeError("not a list")
    return value


def _is_id(value):
    """Whether `value` is a GitHub ID: an integer, never a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _id(value):
    """`value`, a GitHub ID; TypeError for anything else."""
    if not _is_id(value):
        raise TypeError("not an ID")
    return value


def _text(value):
    """`value`, a string; TypeError for anything else."""
    if not isinstance(value, str):
        raise TypeError("not a string")
    return value


def _filled(value):
    """`value`, a string that is not empty; TypeError for anything else."""
    if not _text(value):
        raise TypeError("empty")
    return value


def _required(context, app_id):
    """One required check; classic protection's App ID -1 also means any source."""
    if not isinstance(context, str) or not (app_id is None or _is_id(app_id)):
        raise TypeError("unreadable required check")
    return RequiredCheck(context, None if app_id == -1 else app_id)


def _run(run):
    """A check run as a `_Run`, with App ID None when it names no App; `summarize_checks` refuses an unreadable one."""
    app, conclusion = run.get("app"), run["conclusion"]
    return _Run(_id(run["id"]), _text(run["name"]), _text(run["status"]),
                None if conclusion is None else _text(conclusion), None if app is None else _id(app["id"]))


def _latest_runs(runs, key):
    """The run with the highest ID for each `key(run)`."""
    latest = {}
    for run in runs:
        if key(run) not in latest or run.id > latest[key(run)].id:
            latest[key(run)] = run
    return latest.values()


def _failed(run):
    return run.status == "completed" and run.conclusion in FAILED_CONCLUSIONS


def _status(status):
    """A commit status as (context, state); `summarize_checks` refuses an unreadable one."""
    return _text(status["context"]), _text(status["state"])


FAILED_CONCLUSIONS = ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale")
FAILED_STATES = ("failure", "error")


def summarize_checks(runs, statuses):
    """Pending and failed names (latest check run per name, every commit status), and
    `failed_sources`: [name, App ID] of each App's latest check run of a name that failed."""
    try:
        runs, statuses = [_run(run) for run in runs], [_status(status) for status in statuses]
    except (KeyError, TypeError, AttributeError):
        raise ProviderError("GitHub check list is unreadable; preserve review state") from None
    by_name = _latest_runs(runs, lambda run: run.name)
    by_app = _latest_runs(runs, lambda run: (run.name, run.app_id))
    pending = [run.name for run in by_name if run.status != "completed"]
    failed = [run.name for run in by_name if _failed(run)]
    pending += [context for context, state in statuses if state == "pending"]
    failed += [context for context, state in statuses if state in FAILED_STATES]
    sources = [[run.name, run.app_id] for run in by_app if _failed(run) and run.app_id is not None]
    return {"pending": sorted(set(pending)), "failed": sorted(set(failed)), "failed_sources": sorted(sources)}


def failed_required(checks, required):
    """The names of `required` checks that failed: a check bound to an App only by that App's
    latest check run, an unbound one by name, as `checks["failed"]` lists it."""
    return sorted({check.context for check in required
                   if (check.context in checks["failed"] if check.app_id is None
                       else [check.context, check.app_id] in checks["failed_sources"])})


def gh_get(path):
    """The `gh` CLI adapter: one read with the owner's GitHub sign-in."""
    try:
        run = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=45, check=False)
    except subprocess.TimeoutExpired:
        raise ProviderError("GitHub read timed out; preserve review state") from None
    if run.returncode:
        raise ProviderError("GitHub read failed; preserve review state")
    try:
        return json.loads(run.stdout)
    except ValueError:
        raise ProviderError("GitHub read returned invalid JSON; preserve review state") from None


def pr_number(repository_url, pr_url):
    """The number of a PR URL that belongs to the registered repository."""
    match = re.fullmatch(r"https://github.com/" + re.escape(repo_name(repository_url)) + r"/pull/([1-9][0-9]*)",
                         str(pr_url))
    if not match:
        raise ContractError("PR must belong to registered repository")
    return int(match[1])


def confirm(reads, pr_url, accepted_commit, merge_identity):
    """Confirm the Codex App approved and merged the exact accepted head; a human may still veto."""
    if not merge_identity or not merge_identity.get("login") or not merge_identity.get("type"):
        raise ContractError("Codex merge identity is not configured for this repository")
    number = pr_number(reads.url, pr_url)
    pull = reads.pull(number)
    codex_merge = pull.merged_by == (merge_identity["login"], merge_identity["type"])
    if not pull.merged or pull.head_sha != accepted_commit or not codex_merge or not pull.merge_commit_sha:
        raise ContractError("Codex merge of current accepted head is not confirmed")
    reviews = reads.reviews(number)
    if not reviews.approved_by(merge_identity, accepted_commit):
        raise ContractError("No current Codex approval on accepted head")
    if reviews.veto:
        raise ContractError("A human requested changes; escalate instead of completing")
    endpoint = "repos/" + reads.name + "/pulls/" + str(number)
    return {"accepted_commit": accepted_commit, "merged_commit": pull.merge_commit_sha,
            "reviewer": merge_identity["login"], "merger": pull.merged_by.login, "pr_url": pr_url,
            "evidence": "GitHub REST " + endpoint + ": merged; Codex merger; latest Codex approval on exact head;"
                        " no human change request"}
