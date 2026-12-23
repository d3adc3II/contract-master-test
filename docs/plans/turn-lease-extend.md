# Extend the turn lease on every leased write (D3S-196)

Manual manager change, initiative I-4 (cut coordinator token cost), after Phase 4 of
[coordinator-token-reduction.md](coordinator-token-reduction.md). Design agreed in a
chat session on 2026-12-11 and implemented by Claude in that session
(`docs/policies/skills.md`, "Manual manager changes"). It changes
`contract_master/turns.py`, which is outside `governance_review.allowed_paths`, so a
person merges after Antigravity review and a `cm-trust-review`.

**Goal:** a coordinator turn stops spending requests on `turn-renew`. Session
`88e7664c` (2026-12-11, 114 requests, $6.33) renewed about 10 times and `32bb1b80`
about 5 times, at roughly $0.03–0.05 per standalone call. The cause is the prompt rule
"before every wait or long step and at least every 30 minutes".

**Non-goals:** changing the lease length, `turn-check`, the precheck or the guard;
extending the lease from read-only commands (they take no lease); moving planning
reads into a subagent.

## Decided by the owner

- N = **30 minutes**: renew only before a wait that may pass 30 minutes with no leased
  command. That leaves 30 minutes of margin against the 60-minute lease.
- Claude implements this change here.

## Design

`TurnLease.require(db, lease)` keeps its checks (same lease, not expired). When they
pass it runs `UPDATE turn_lease SET expires=MAX(expires, now + DEFAULT_MINUTES*60)`
in the caller's open transaction. It still never opens a transaction of its own, so a
write that rolls back also rolls back the extension. A refused lease is never
extended.

Every lease-checked path already goes through `require`:

- `Manager`: `Store.transaction(write=True)` calls `Store.authorize` right after
  `BEGIN IMMEDIATE`, and `Manager.__init__` binds it to `require`. That includes the
  re-authorization after provider reads (`Manager._authorize_merge`).
- `Governance`: every writing method calls `_require` first. `get` and `list` open a
  write transaction without a lease, but they only read. Since they never call
  `require`, they do not extend the lease, which is correct.

Consequences:

- A lease started with `turn-start --minutes 30` grows to 60 minutes on its first
  leased write (the `MAX` never shortens a longer one).
- A turn that crashes holds the lease, and with it the guard and `turn-check`, for up
  to 60 minutes after its last successful write. Today the bound is 60 minutes after
  the last renew: the same bound.
- `turn-start`, `turn-renew`, `turn-end` and `turn-check` are unchanged. `turn-renew`
  stays for long waits: CodeRabbit (up to 20 minutes), `antigravity-verify`, worker
  waits.

## Steps

1. Tests first, in `tests/test_turns.py`: a successful leased write extends `expires`;
   a rolled-back write does not; an expired lease is refused and not extended; a lease
   taken over is refused and not extended; a longer lease is not shortened; a lease
   nobody uses still expires on time (the crashed-turn test stays green).
   `tests/test_docs.py` pins the new renew rule and forbids the 30-minute rule.
   Two fencing tests in `tests/test_coordinator_fencing.py` (lease expiry during a
   Linear readback, lost lease on an ambiguous provider error) moved the clock 61 s
   past a 60 s lease. Each leased write before the provider call now extends the lease
   to 60 minutes, so they move it `DEFAULT_MINUTES * 60 + 1` seconds instead. Their
   assertions are unchanged: a provider call that outlasts the lease still stops the
   write.
2. `contract_master/turns.py`: the extension in `require`.
3. `docs/operations/coordinator-prompt.md` (Lease) and `docs/operations/orca.md`:
   the new rule.
4. `python3 -m unittest discover -s tests -v`.

## Acceptance after merge (not a test)

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:e2469977cdb6f21c84c0c1bf312b849e6db96b909118393bf27926e900c6e706 -->

The first coordinator turn after the merge runs at most 2 standalone `turn-renew`
calls, measured with `scripts/coordinator_cost.py` plus a transcript count.

The coordinator prompt supersedes the original wait-only 30-minute rule above.
It targets renewal after 45 minutes without a committed leased write or successful
renewal, including during read-only work. On the default 60-minute lease, a
95-minute read-only stretch can renew at minutes 45 and 90 and stay covered
throughout. Renew early if a step could reach expiry, and split or defer work
that cannot fit in a fresh lease. For the first turn, close out early and report
remaining work if continuing would require a third standalone renewal.

<!-- /coderabbit-ai-generated:v1 -->
