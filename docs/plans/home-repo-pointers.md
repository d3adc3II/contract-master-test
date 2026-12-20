# contract-master as the Home Repo (D3S-277)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-277](https://linear.app/d3space/issue/D3S-277). Owner approved this plan on 2026-12-20.

## Why

Agents start in contract-master but have no list of the sibling repositories, where they
are, or how to get them.

## Design

1. `AGENTS.md` ends with an "Other Repos" section: one pointer each for pve-orchenv,
   subscription-tracker, cf-mcp-gw, corp-integrated-dashboard and dotfiles.
2. Paths are relative (`../<name>`), because the checkouts sit side by side and this
   repository is public and shared.
3. The `AGENTS.md` limit in `tests/test_docs.py` rises from 50 to 60 lines.

## What the inventory found

Nothing moves. Shared policies, contracts and templates already live here. The `cm-*`
skills are specific to this repository. The `beads` skill copies are identical and
installed by `bd setup`. `ai-config/AGENTS.md` stays in dotfiles, whose scripts deploy it.

## Not in this change

- Child repositories are not edited. DeepSeek and Antigravity load no skills, so the
  workflow rules repeated in each `AGENTS.md` stay.
- The outdated verifier role in subscription-tracker, cf-mcp-gw and
  corp-integrated-dashboard is a separate task.

## Tests

`tests/test_docs.py` checks each pointer's name, path and clone URL, and the line limit.
