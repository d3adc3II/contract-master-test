# Current-state HANDOFF and no coordinator turn log (D3S-176)

Manual manager change, I-3 Wave 1. Approved design: chat session 2026-12-07.
Implemented by Claude in that session (`docs/policies/skills.md`, "Manual
manager changes"). `docs/operations/history.md` and `orca.md` are outside
`governance_review.allowed_paths`, so a person merges this PR.

**Goal:** `docs/operations/HANDOFF.md`, which every agent reads, holds only what is
true now; history stays available but off the reading list; the 1 MB local turn
log stops growing.

## Decisions

- HANDOFF.md: 40 lines or fewer, sections Open blockers, Owner actions, Rollback
  deadlines, Next action. Every line checked against live state on 2026-12-07
  (Orca automations, manager database, Linear).
- The old HANDOFF.md moves verbatim to `docs/operations/history.md` ("HANDOFF log to
  2026-12-06"), title demoted. history.md is not pinned, not a documentation
  entry point and not on the AGENTS.md reading list.
- Procedures that existed only in HANDOFF.md: the `--environment cm-worker` route
  (line 45) is stale (orca.md "DeepSeek workers on the paired alma-worker server" is
  current) and is dropped. The dispatch quirks are already in the coordinator
  prompt and orca.md. Nothing else is a live procedure.
- pilot.md: each gate keeps its rule and gains a one-line current status; the dated
  evidence moves verbatim to history.md ("Pilot gate evidence"). Gate numbers stay
  (onboarding links "pilot gate 6"). The three "not yet fixed" findings of gate 8 are
  marked resolved (intake skips closed issues; the Enter quirk is documented; `codex
  exec` is no longer used).
- Turn log: the owner does not read `.state/coordinator-turn-HANDOFF.md`, and no
  prompt reads it. The coordinator prompt now says not to write it; HANDOFF goes only
  through the manager `handoff` command. The file is moved to
  `.state/archive/coordinator-turn-HANDOFF-2026-12-07.md` on ntnsg-rh3 (not in git).

## Steps

- [ ] 1. Tests first in `tests/test_docs.py::HandoffDocsTests` (expect FAIL):
  HANDOFF.md has at most 40 lines, no "pilot gate 8" title and no "Codex confirms";
  history.md exists and holds the old log ("Gate 8 **passed**", "RH1 stopped") and the
  pilot evidence ("Live test passed 2026-10-29"); coordinator-prompt.md names
  `coordinator-turn-HANDOFF.md` with "Do not write"; AGENTS.md and the registry do not
  list history.md.
- [ ] 2. Move history; write the new HANDOFF.md, pilot.md and prompt rule; tests pass.
- [ ] 3. Archive the turn log on ntnsg-rh3; note it in orca.md.
- [ ] 4. `python3 -m unittest discover -s tests -v`; commit, push, PR linking D3S-176.
