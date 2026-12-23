# Smaller coordinator turn outputs (D3S-186)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes").
Part of initiative I-4; follows Phases 2 and 3 of the
[coordinator token reduction](coordinator-token-reduction.md) plan.

## Why

Run 833 (2026-12-09) was an idle turn: 18 requests, $0.83. It read `adapters.py` and
grepped for `enqueue` because one reconcile outcome had no issue name; the summary
listed 98 "Revision already accounted for" rows for 49 tasks; the inline `review-list`
filter still printed 11.3K characters; and the turn read the whole 15K-character prompt
plus parts of `orca.md` with an empty brief.

## Goals, non-goals, anti-goals

- **Goal:** every reconcile outcome names its issue, the summary lists each name once
  per reason, `review-list --summary` gives one short row per open record, and an idle
  turn runs from a core prompt of at most 7.5K characters.
- **Non-goal:** changing reconcile's decisions, the outbox, any gate, the precheck or
  the preflight idle-skip (D5); the follow-up hook (D3S-185).
- **Anti-goal:** a phase rule that a turn no longer reaches. Every moved rule stays
  pinned by `tests/test_docs.py` in the section the core names for its work.

## Root cause of the duplicate rows

Confirmed in `/tmp/contract-master-reconcile-wf2o_17f.json`: each of the 49 tasks
appears once from the project listing (`Intake._triage`, outcome 0) and once from
`Manager.reconsider` (outcome 122), which revisits every stored snapshot. Both passes
are needed (reconsider catches dependency changes), so the summary removes the
duplicate; the full output file keeps both.

## Approaches

| Option | Trade-off | Verdict |
|---|---|---|
| Phase procedures in one `coordinator-phases.md`, a section per phase, read by grep | one file to keep in step; matches how `orca.md` is read | **chosen (owner, 2026-12-10)** |
| One file per phase under `docs/operations/coordinator/` | smallest reads, seven files to keep in step | rejected |
| Remove duplicates in reconcile itself | changes reconcile's output, which the full file must keep | rejected |
| Change `review-list`'s default | breaks callers such as the bots | rejected: add a flag |

## Design

1. `Manager.intake` adds `issue` (the Linear identifier) to every outcome; the two
   incomplete-block outcomes in `adapters.py` carry `summary["identifier"]`.
   `summarize_reconcile` names an outcome by its issue (a queued one as
   `ISSUE task-…`, since the turn needs the task ID to claim it) and lists each name
   once per reason. `total` still counts every outcome.
2. `review-list --summary` returns `{"rows": [...], "closed": {phase: count}}`: one row
   per open record with `key`, `phase`, 12-character `head_sha`, `reason` and `url`;
   records in `done`, `closed` or `escalated` are only counted. It reuses
   `brief.review_rows`, which the turn brief already uses.
3. `coordinator-prompt.md` keeps the core: role and guard, lease and receipts, the
   brief, reconcile, governance discovery, manager reads, outbox and trust rules, the
   closeout, the follow-up rule and the command sheet. Phase procedures move to
   `coordinator-phases.md`: Governance, Planning, Dispatch, Verification, Merge and
   completion, Settle external, Recovery. The core has a table naming which section
   to read for which brief or reconcile signal.

## Steps (test first)

1. `tests/test_coordinator_outputs.py`: incomplete outcomes carry the identifier, no
   `(unnamed)` and no duplicate under a reason, `review-list --summary` row fields and
   counted closed records, a CLI run under 2K characters.
2. `tests/test_docs.py`: read pinned rules from the core or from the named section of
   `coordinator-phases.md`; the core is at most 7,500 characters and names every
   section; every section exists.
3. Code, then the prompt split, then `AGENTS.md` and `orca.md` references.
4. `python3 -m unittest discover -s tests -v`; PR after D3S-185 merges (rebase on it;
   both edit the follow-up paragraph). `cm-trust-review`: the split changes what
   every turn reads.
