# Let Linear reads through the coordinator guard (D3S-280)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-280](https://linear.app/d3space/issue/D3S-280). Owner asked for it on 2026-12-20.

## Why

During a turn lease the guard refuses every Linear MCP read as "a Linear write". It knows
reads only by the prefixes `get_`, `list_`, `search_` and `extract_`, and the connected
servers now use names like `SearchEntities`.

## Design

1. `contract_master/guard.py` also accepts names that start with a read verb followed by a
   capital letter: Aggregate, Describe, Extract, Get, List, Query, Read, Retrieve, Search,
   View.
2. `CheckTriageResponsibility` is accepted by its full name, because "Check" can also mean
   a write.
3. Every other name stays refused, including verbs the guard does not know. The old
   prefixes work as before.

Rejected: a list of exact read names. It is stricter, but each new read tool would be
refused again until someone adds it. The guard is a rail for an honest agent, and the old
rule already trusted verbs.

## Not in this change

- Shell-wrapped `orca linear` writes (Beads `contract-master-ip6`).
- The Workflow tool during a turn (Beads `contract-master-9xh`).

## Tests

`tests/test_guard.py` checks all 51 read tools that both servers exposed on 2026-12-20,
at least one write tool per write verb, and unknown or near-miss names.
