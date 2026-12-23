# Remove contract-master's own OpenCode model pin (D3S-182 follow-up)

Manual manager change, asked for by the owner in a chat session on 2026-12-08 and made
by Claude in that session (`docs/policies/skills.md`, "Manual manager changes").
It touches files outside `governance_review.allowed_paths`, so a person merges.

**Goal:** contract-master tasks on `alma-worker` run on the same model as every other
repository: the host pin `opencode-go/deepseek-v4.1-flash` from pve-orchenv
`worker_host` (D3S-182, merged `01ca47b`).

**Why:** the provider probe on 2026-12-08 ran a contract-master worker on `openrouter`
while a pve-orchenv worker on the same host ran on `opencode-go`. The cause is
`.opencode/opencode.json`, committed in `d252d09` for the 2026-10 capability probe: an
OpenCode project config overrides the host config. Keeping it means two providers, two
stored keys, per-repository cost and failure behaviour, and docs that describe a pin the
host no longer uses.

## Options

1. **Chosen: remove the project config** (and its template
   `config/deepseek-opencode-project.json`, which nothing reads). The host config becomes
   the only pin, as for every other registered repository.
2. Rejected: repin it to `opencode-go/deepseek-v4.1-flash`. It works, but keeps a second
   copy of the pin that must change with every host switch and can silently diverge again.

## Steps

1. Test first (`tests/test_docs.py`, `WorkerModelTests`): the repository has no
   `.opencode/` and no project template; the runner evidence names the OpenCode Go probe;
   the alma-worker layout names the new pin and not the OpenRouter one; the key section is
   `Provider key` and the knowledge note links it. All three tests failed before step 2.
2. Remove `.opencode/opencode.json` and `config/deepseek-opencode-project.json`.
3. Update `config/deepseek-runner.json` evidence with the 2026-12-08 probe.
4. Update `docs/operations/worker-host.md` (credential sentence, layout table, `Provider
   key` section), `docs/knowledge/opencode-provider-keys.md` and
   `docs/operations/runner-verification.md` (launch behaviour, the new probe section).
   History documents and the rh1-d3 sections stay as written: they record what was true.
5. Run `python3 -m unittest discover -s tests -v`.

## After merge (owner)

- Run one supervised contract-master probe on `alma-worker`; it must report provider
  `opencode-go`. Only then remove the old OpenRouter key from the worker
  (`opencode2 auth logout`, with the service environment from `worker-host.md`).
- Existing worktrees on the VM keep their old `.opencode/opencode.json` until they are
  removed; new task worktrees start from the merged `main`.
