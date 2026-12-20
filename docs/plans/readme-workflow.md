# README: current workflow (D3S-285)

`README.md` showed an older workflow. Bring it in line with `docs/policies/workflow.md`,
`docs/policies/skills.md` and `config/orca-automation.json`.

1. Redraw the diagram: `needs-approval` hold, manager checks and PR, rework only for
   blocking corrections.
2. Add "How work runs": short rules, each linking to the policy that owns it.
3. Correct the coordinator schedule; link Skills by phase and the glossary.

No policy or code change. No new test: nothing here is behaviour, and the existing suite
must stay green.
