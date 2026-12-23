# Clean up AGENTS.md and CLAUDE.md (D3S-175)

Manual manager change, I-3 Wave 1. Approved design: chat session 2026-12-07.
Implemented by Claude in that session (`docs/policies/skills.md`, "Manual
manager changes"); merged by Antigravity review with the Codex App, or by a person.

**Goal:** AGENTS.md and CLAUDE.md are short, current and agree with the workflow
policy: one Beads section, Antigravity as verifier, no stale rules or placeholders.

## Decisions

- The three `bd setup` blocks (CLAUDE.md minimal, AGENTS.md full, AGENTS.md codex)
  are removed with their `BEGIN/END BEADS` markers. The `bd prime` SessionStart
  hook already loads the full Beads guide, so the blocks only repeated it.
- One hand-written Beads section in AGENTS.md states the decided scope (I-3,
  2026-12-06): Beads tracks bugs in contract-master itself, `bd remember` holds
  agent lessons, Linear owns requirements and all target-repository work. It says
  not to rerun `bd setup claude|codex` (that writes the blocks back) and to use
  `bd setup <recipe> --check` instead.
- "Claude's role here" in CLAUDE.md keeps its meaning; only the placeholders and
  the Beads block go. CLAUDE.md gets a two-line Build & Test pointer.
- Stale Codex-as-verifier text is fixed in comments and docs only; runtime
  messages about the Codex App merge identity keep their meaning.
- workflow.md: requests usually start in a chat with Claude, but a person may write
  an issue directly; such issues need no approval label (fixes :38 vs :51).
- Key paths: `review-merge --live` also reads the GitHub App key; say so in
  context-and-security.md and orca.md.

## Steps

- [ ] 1. Add `tests/test_docs.py::AgentInstructionTests` (test first, expect FAIL):
  AGENTS.md contains exactly one `## Beads` heading and no `BEGIN BEADS`;
  CLAUDE.md contains no `BEGIN BEADS`, no `_Add your`, and still contains
  `Never give\nimplementation to a Claude worker`-equivalent text ("Claude does not implement");
  neither file contains "for ALL" or "external issue trackers" or
  "during initial implementation".
- [ ] 2. Edit AGENTS.md, CLAUDE.md as decided; tests pass.
- [ ] 3. Fix Codex verifier wording: docs/contracts/v1.md (Codex → Antigravity as
  verifier), contract_master/phases.py:17, guard.py:1 docstring, github.py:35
  docstring, docs/operations/verification.md (mark history), orca.md:118 (bots run
  on the Codex CLI agent; not the verifier).
- [ ] 4. workflow.md human-written issues; key paths in context-and-security.md and
  orca.md.
- [ ] 5. Acceptance grep from the issue; `python3 -m unittest discover -s tests -v`.
- [ ] 6. Commit, push, open PR linking D3S-175.
