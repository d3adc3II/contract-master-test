# Let Linear reads through the coordinator guard (D3S-280)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-280](https://linear.app/d3space/issue/D3S-280). Owner asked for it on 2026-12-20.

## Why

During a turn lease the guard refuses every Linear MCP read as "a Linear write". It knows
reads only by the prefixes `get_`, `list_`, `search_` and `extract_`, and the connected
servers now use names like `SearchEntities`.

## Design

1. `contract_master/guard.py` also accepts the exact names of the 51 read tools that both
   servers exposed on 2026-12-20 (`LINEAR_READ_TOOLS`).
2. Every other name stays refused, including read-like ones such as `GetOrCreateIssue`.
3. The old prefixes work as before (`LINEAR_READ_PREFIXES`).

Rejected: matching on read verbs such as `Get` or `List`. New read tools would pass without
a change here, but so would an unknown write tool named like a read. The cost of the list
is that a new read tool stays blocked during a turn until someone adds it.

This replaces the Linear MCP read rule in `claude-authored-issues.md`.

## Not in this change

- Shell-wrapped `orca linear` writes (Beads `contract-master-ip6`).
- The Workflow tool during a turn (Beads `contract-master-9xh`).

## Tests

`tests/test_guard.py` checks all 51 read tools that both servers exposed on 2026-12-20,
at least one write tool per write verb, and unknown, near-miss and read-like names.
