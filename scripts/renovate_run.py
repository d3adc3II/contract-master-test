#!/usr/bin/env python3
"""Run the pinned self-hosted Renovate per organization and check the result (D3S-190, D3S-191).

Design: docs/plans/renovate-runner.md. Settings: config/renovate-runner.json.

    renovate_run.py                          dry run: Renovate writes nothing, every token is read-only
    renovate_run.py --live                   create or update each repository's Dependency Dashboard issue
    renovate_run.py --live --pull-requests   also open pull requests in the `pull_requests` repositories

Without --pull-requests every repository is dashboard-only. With it, the `pull_requests` repositories run in
a separate container with a separate token; only a live one may push code or open a pull request, and only
in those repositories. RENOVATE_RUN_LOG_LEVEL=debug raises Renovate's log level for a proof run. Prints a JSON
report; exit 0 only if every repository is fine.
"""
import argparse
import json
import os
import subprocess
import sys
from http.client import HTTPException
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from contract_master import github_app  # noqa: E402
from contract_master.contracts import ProviderError  # noqa: E402

CONFIG = ROOT / "config/renovate-runner.json"
LOGS = Path("~/.local/state/contract-master/renovate").expanduser()
TIMEOUT_SECONDS = 1800  # per organization; an installation token lives for one hour
DASHBOARD = "Dependency Dashboard"
BRANCH = "renovate/"
MAX_PULL_PAGES = 10  # 1000 open pull requests; more fails that repository instead of judging part of them
NO_CONFIG = "disabled-no-config"
WARN, ERROR = 40, 50
UNREADABLE = (ProviderError, OSError, HTTPException, KeyError, TypeError, ValueError, AttributeError)


def mint(app, installation_id, repos, live, pull_requests, http, key_reader, signer):
    """An installation token for `repos` only. Only a live pull-request run may write code, pull requests or
    commit statuses; Renovate sets a status on each branch it creates, and a refused one aborts the repository."""
    assertion = github_app.jwt(app["app_id"], key_reader(app["key_reference"]), signer=signer)
    code = "write" if live and pull_requests else "read"
    permissions = {"contents": code, "pull_requests": code, "vulnerability_alerts": "read",
                   "metadata": "read", "issues": "write" if live else "read"}
    if pull_requests:
        permissions["statuses"] = code
    body = {"repositories": repos, "permissions": permissions}
    path = "/app/installations/" + str(installation_id) + "/access_tokens"
    try:
        token = http("POST", path, body, "Bearer " + assertion).get("token")
    except ProviderError:
        raise
    except UNREADABLE as exc:
        raise ProviderError("could not read GitHub's answer to the token request: " + type(exc).__name__) from None
    if not token:
        raise ProviderError("GitHub did not return an installation token")
    return token


def lanes(installation, enabled):
    """(label, repository names, pull_requests) per run: dashboard-only first, then pull requests.

    Without `enabled` (the --pull-requests flag) every repository runs dashboard-only, as before D3S-191."""
    names, wanted = installation["repositories"], installation.get("pull_requests", [])
    stray = [installation["owner"] + "/" + name for name in wanted if name not in names]
    if stray:
        raise ValueError("pull_requests outside its repositories: " + ", ".join(stray))
    owner = installation["owner"]
    if not enabled:
        return [(owner, list(names), False)]
    found = [(owner, [name for name in names if name not in wanted], False), (owner + "-pr", list(wanted), True)]
    return [lane for lane in found if lane[1]]


def forced(config, pull_requests):
    """The forced settings; a pull-request run lifts only the top-level dashboard approval and adds its own.

    Its approval rules are `pull_request_rules`, passed as ordinary settings: a forced `packageRules`
    would replace the rules Renovate generates for vulnerability alerts (D3S-191, PR #186)."""
    if not pull_requests:
        return config["force"]
    force = {key: value for key, value in config["force"].items() if key != "dependencyDashboardApproval"}
    force.update(config["pull_request_force"])
    return force


def settings(config, repos, live, pull_requests):
    """All of Renovate's configuration for one run: only a live run may write, only a pull-request run has rules."""
    told = {"platform": "github", "repositories": repos, "onboarding": False, "requireConfig": "required",
            "exitCodeForErrors": True, "force": forced(config, pull_requests)}
    if pull_requests and config["pull_request_rules"]:
        told["packageRules"] = config["pull_request_rules"]
    if not live:
        told["dryRun"] = "full"
    return told


def text(output):
    return output.decode(errors="replace") if isinstance(output, bytes) else output or ""


def save(path, output):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        handle.write(output)


def execute(image, label, token, told, logs, run):
    """Run the container; return its log lines and the reasons the run itself failed."""
    env = dict(os.environ, RENOVATE_TOKEN=token, RENOVATE_CONFIG=json.dumps(told), LOG_FORMAT="json",
               LOG_LEVEL=os.environ.get("RENOVATE_RUN_LOG_LEVEL") or "info")
    name = "renovate-" + label
    # Variables are passed by name, so the token is in no argument list. Rootless podman cannot create a
    # systemd cgroup from an Orca session.
    argv = ["podman", "run", "--rm", "--name", name, "--cgroups=disabled", "--cap-drop=all",
            "--security-opt=no-new-privileges", "--env", "RENOVATE_TOKEN", "--env", "RENOVATE_CONFIG",
            "--env", "LOG_FORMAT", "--env", "LOG_LEVEL", image]
    errors = []
    try:
        result = run(argv, env=env, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
        output, stderr = text(result.stdout), text(result.stderr)
        if result.returncode:
            errors.append("Renovate failed (exit " + str(result.returncode) + ")")
    except subprocess.TimeoutExpired as expired:
        output, stderr = text(expired.stdout), text(expired.stderr)
        errors.append("Renovate timed out after " + str(TIMEOUT_SECONDS) + " s")
        try:
            run(["podman", "rm", "--force", name], capture_output=True, timeout=60, check=True)
        except (OSError, subprocess.SubprocessError):
            errors.append("container " + name + " may still be running: podman rm failed")
    # Both the saved log and the report are built from this output, so the token is removed before either.
    output, stderr = output.replace(token, "***"), stderr.replace(token, "***")
    save(logs / (label + ".log"), output + stderr)
    return records(output), errors


def records(output):
    found = []
    for line in output.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            found.append(record)
    return found


def messages(lines, test):
    return list(dict.fromkeys(": ".join(str(line[key]) for key in ("msg", "errorMessage") if line.get(key))
                              for line in lines if test(line.get("level") or 0)))


def judge(lines, read_issues, read_pulls, live, pull_requests):
    """One repository's row: what Renovate logged for it and what GitHub shows afterwards.

    Where pull requests may open, the App's open pull requests are judged by branch (`read_pulls`);
    anywhere else every open App pull request is a problem."""
    result = next((line.get("result") for line in lines if line.get("msg") == "Repository finished"), None)
    row = {"result": result, "dashboard": None, "problems": messages(lines, lambda level: level >= ERROR),
           "warnings": messages(lines, lambda level: WARN <= level < ERROR)}
    if result is None:
        row["problems"].append("Renovate did not finish this repository")
    elif result not in ("done", NO_CONFIG):
        row["problems"].append("Renovate ended with: " + str(result))
    try:
        issues = read_issues()
        if not pull_requests:
            row["problems"] += ["unexpected open pull request: " + issue["html_url"] for issue in issues
                                if "pull_request" in issue]
        row["dashboard"] = next((issue["html_url"] for issue in issues if issue["title"] == DASHBOARD
                                 and "pull_request" not in issue), None)
    except UNREADABLE as exc:
        row["problems"].append("could not read its issues on GitHub: " + (str(exc) or type(exc).__name__))
        return row
    if pull_requests:
        try:
            row["problems"] += ["open pull request not on a renovate/ branch: " + pull["html_url"]
                                for pull in read_pulls() if not pull["head"]["ref"].startswith(BRANCH)]
        except UNREADABLE as exc:
            row["problems"].append("could not read its pull requests on GitHub: " + (str(exc) or type(exc).__name__))
            return row
    if live and result == "done" and not row["dashboard"]:
        row["problems"].append("no open " + DASHBOARD + " issue")
    return row


def run_all(config, live, logs, pull_requests=False, http=github_app.http, run=subprocess.run,
            key_reader=github_app.read_key, signer=github_app.sign):
    report = {"ok": False, "live": live, "version": config["version"], "repositories": {}, "errors": []}
    for installation in config["installations"]:
        owner = installation["owner"]
        try:
            runs = lanes(installation, pull_requests)
        except ValueError as exc:
            # Refused before any token: every repository of this organization reports that it did not finish.
            report["errors"].append(owner + ": " + str(exc))
            runs = [(owner, installation["repositories"], None)]
        for label, names, opens in runs:
            run_lane(config, live, logs, report, installation, label, names, opens, http, run, key_reader, signer)
    report["ok"] = not report["errors"] and not any(row["problems"] for row in report["repositories"].values())
    return report


def run_lane(config, live, logs, report, installation, label, names, pull_requests, http, run, key_reader, signer):
    """One container run; `pull_requests` None means the organization was refused and nothing runs."""
    owner = installation["owner"]
    repos = [owner + "/" + name for name in names]
    token, lines, errors, bot = None, [], [], config["app"]["slug"]
    if pull_requests is not None:
        try:
            token = mint(config["app"], installation["installation_id"], names, live, pull_requests, http,
                         key_reader, signer)
            lines, errors = execute(config["image"], label, token, settings(config, repos, live, pull_requests),
                                    logs, run)
        except (ProviderError, OSError, subprocess.SubprocessError) as exc:
            errors.append(str(exc))
        errors += messages([line for line in lines if line.get("repository") not in repos],
                           lambda level: level >= ERROR)
        report["errors"] += [label + ": " + error for error in errors]
    for repo in repos:
        def read(path):
            if not token:
                raise ProviderError("no installation token")
            return http("GET", path, None, "token " + token)

        def read_issues(repo=repo):
            return read("/repos/" + repo + "/issues?state=open&per_page=100&creator=" + bot + "%5Bbot%5D")

        def read_pulls(repo=repo):
            pulls = []
            for page in range(1, MAX_PULL_PAGES + 1):
                batch = read("/repos/" + repo + "/pulls?state=open&per_page=100&page=" + str(page))
                pulls += batch
                if len(batch) < 100:
                    return [pull for pull in pulls if pull["user"]["login"] == bot + "[bot]"]
            raise ProviderError("more than " + str(MAX_PULL_PAGES * 100) + " open pull requests")
        own = [line for line in lines if line.get("repository") == repo]
        report["repositories"][repo] = judge(own, read_issues, read_pulls, live, bool(pull_requests))


def main(argv=None, runner=run_all):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="write the Dependency Dashboard issues")
    parser.add_argument("--pull-requests", action="store_true",
                        help="run the pull_requests repositories in their own lane; with --live, open pull requests")
    args = parser.parse_args(argv)
    report = runner(json.loads(CONFIG.read_text()), args.live, LOGS, args.pull_requests)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
