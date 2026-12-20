# Home Repo follow-up: stale local checkouts (D3S-282)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-282](https://linear.app/d3space/issue/D3S-282); follows
[home-repo-pointers.md](home-repo-pointers.md). Owner approved this plan on 2026-12-20.

## Why

The "Other Repos" pointers lead to local checkouts that can be behind GitHub. On
2026-12-20, four of the five were 4 to 6 commits behind their default branch, so an agent
could read outdated rules or code.

## Design

1. "Other Repos" in `AGENTS.md` tells agents to run `git fetch` and read `origin/main`
   before relying on a local checkout. Updating the checkouts once would not last, and some
   hold a person's branch or uncommitted changes.
2. `GLOSSARY.md` defines "Home Repo".

## Not in this change

- No further repositories are listed, including action1-dashboard, which is registered.
- No skills move here: they are installed or specific to one repository.
- Personal instructions stay where they are.

## Tests

`tests/test_docs.py` checks the new rule in "Other Repos". The 60-line limit on `AGENTS.md`
is unchanged.
