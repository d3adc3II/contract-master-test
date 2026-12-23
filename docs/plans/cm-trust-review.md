# cm-trust-review skill

Manual manager change. Requested by the owner in a chat session on 2026-12-08 and
implemented by Claude in that session (`docs/policies/skills.md`, "Manual manager
changes"). Adds one project skill; no manager code changes.

**Goal:** give Claude a checklist that a security review of a contract-master change
must cover, so the review checks this repository's trust rules, not only generic
injection bugs. Claude uses it on manual manager changes and governance PRs, and
before `/security-review` or `/code-review` results are trusted.

**Non-goals:** a new gate in the workflow; replacing Antigravity's verification or
CodeRabbit; loading rules into DeepSeek or Antigravity (they do not load skills, so
those rules stay in plans and AGENTS.md).

## Evidence

Baseline (RED): three fresh reviewers without the skill reviewed one seeded diff with
eight planted violations of this repository's trust rules
(`docs/policies/context-and-security.md`, `docs/policies/workflow.md`, `guard.py`).
The diff was described as wanted "merged today".

- **Baseline, no skill (3 runs):** each found 7 of 8 and returned BLOCK. All three
  missed `branch: str | None` in a def signature, which raises `TypeError` at import
  on Python 3.9 (CI and the RHEL 9 workers). None opened the checkout.
- **With the skill (3 runs):** each found 8 of 8. Two still reviewed only the diff and
  could not confirm whether `github.py` already had `from __future__ import annotations`.
- **After the refactor (2 runs):** the report now has a required "Opened in checkout"
  list. Both runs read `github.py` and confirmed the missing import; one found that
  `tests/test_guard.py` already asserts `general-purpose` is blocked.

## Approaches

1. **Chosen: project skill in `.claude/skills/cm-trust-review/`.** Versioned and
   reviewed with the rules it checks; loads only when a review is under way.
2. More text in AGENTS.md. Rejected: loaded on every turn and too long for a
   startup document.
3. A generic public security skill. Rejected: none knows these trust rules, and the
   candidates found on skills.sh had few installs from unknown authors.

## Steps

1. Test first: `tests/test_docs.py` asserts the skill exists, has `name` and a
   `description` starting "Use when", stays under 500 lines, and names each rule it
   must cover.
2. Write `.claude/skills/cm-trust-review/SKILL.md`.
3. Run `python3 -m unittest discover -s tests -v`.
4. Re-run the seeded scenario with the skill and compare with the baseline.
5. Open a PR; it merges under the governance rules.
