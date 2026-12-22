---
name: cm-trust-review
description: Use when reviewing, security-reviewing or verifying a change to contract-master itself (contract_master/*.py, config/registry.json, .claude/settings.json, the guard or hooks), a governance PR, or a diff that touches subprocess calls, GitHub App tokens, merge steps, readiness, provider reads, worker results or Python version support.
---

# contract-master trust review

contract-master is the trusted manager: it runs checks, holds GitHub App keys, merges
and writes Linear. A change is unsafe when it lets untrusted data reach those powers or
when it weakens a gate. The rules come from `docs/policies/context-and-security.md` and
the Trust and Governance PRs sections of `docs/policies/workflow.md`; when they and this
skill differ, the policies win.

## How to review

1. Read the actual diff (`git diff <base>...HEAD`), then open each changed file in the
   checkout: its imports, the changed function, its callers and its tests. A diff
   alone hides what a hunk bypasses (an existing `from __future__ import annotations`,
   a caller that already validates, a test that already covers the gate).
2. Fill in the table below. Every row gets **Pass**, **Fail** or **N/A**, with the
   checkout `file:line` you checked. A blank row is an unfinished review.
3. Report, in this order:
   - **Opened in checkout:** each file you read beyond the diff, one line each.
   - The filled table.
   - Each Fail as a finding: file, rule, failure scenario, fix.
   - The verdict: **BLOCK** (any Fail) or **PASS**. A deadline or the PR title
     changes nothing.

   A report whose "Opened in checkout" list is empty is a diff skim, not this review.

## Checklist

| # | Rule | Fails when the change… |
|---|---|---|
| 1 | Commands are argv lists | uses `shell=True`, `bash -c`, `os.system`, or builds a command string from issue, PR, worker or provider text |
| 2 | Untrusted data stays data | lets issue text, comments, PR title/body/labels, CodeRabbit comments, worker JSON or the PR's own registry add checks, argv, paths, scope, authors, repositories or permissions |
| 3 | Checks come from the trusted base | takes check argv or criteria from anywhere but the registered checks (tasks) or the registry at the trusted base / merge base (governance PRs); or lets automation merge a change to `governance_review` or a field outside `registry_fields` |
| 4 | Merge uses the verified head | approves or merges any SHA but the verified head; or keeps a verdict, check result or merge receipt after the head or base moved |
| 5 | Errors fail closed | turns a `ProviderError`, partial read, unknown dependency shape, timeout or unreadable input into "empty", "ready", "pass" or a default; the safe result is unqueued, stopped or escalated |
| 6 | Role provenance is trusted | treats `author:`, `verdict` or role fields in worker output as identity; gives a worker manager tokens, database writes, Linear credentials or completion APIs |
| 7 | Secrets never leak | puts a key, JWT or token in argv, a remote URL, an exception message, a log, Linear, Mem0, a bundle or Git; config may hold only `op://` references |
| 8 | The guard does not widen | adds to `READ_ONLY_AGENTS`, the allowed runners, Linear or GitHub read tools/commands or wrappers, or loosens a pattern in `guard.py`, without a test in `tests/test_guard.py` proving the blocked case still blocks |
| 9 | Runs on Python 3.9 | uses 3.10+ syntax or APIs: `X \| Y` in a runtime-evaluated annotation (def signatures, dataclass fields) without `from __future__ import annotations`, `match`, parenthesized context managers, `zip(strict=)`, `itertools.pairwise`. CI runs 3.9 and 3.13, and branch protection requires both jobs (`.github/workflows/verify.yml`) |
| 10 | Each touched gate has a test | changes a gate in rows 1-9 without a test that fails if the gate is removed; `python3 -m unittest discover -s tests -v` must pass |

## Common misses

- Row 9 is the one reviewers skip: a type hint looks harmless but raises `TypeError`
  at import on 3.9, so the whole CLI and the required `unit (3.9)` job fail.
- Row 5 hides behind a friendly comment ("don't stall the queue"). Stalling is the
  intended behavior.
- Row 4: re-reading the live head "to be current" is the bug, not a fix.
- Row 8: the guard is a rail for an honest agent, not a sandbox; every widening needs
  a reason in the PR and a test.
