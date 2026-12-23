# DeepSeek runner capability verification

Verified 2026-10-25 for [D3S-101](https://linear.app/d3space/issue/D3S-101).
**Verdict: real coding capabilities passed; production runner remains disabled.**

## Actual client and model

- User's “onecode” request was interpreted as installed OpenCode.
- Installed CLI: OpenCode **2.1.4**; Orca client adapter: **opencode2**.
- Provider/model observed in the actual provider session: OpenRouter,
  `deepseek/deepseek-v4.1-flash-1017`, variant `default`.
- Provider session: `ses_e8e6cdec7ffes1aTO1bK7tC0xE`.
- Reported provider cost: approximately **US$0.0074** for this fixture.
- Existing client authentication was used without reading/printing credential
  values or provisioning credentials. Its 1Password provenance was not verified.

Model identity was read from the exported session's top-level and assistant
message metadata. It was not inferred from requested launch arguments. Only the
allowlisted provenance fields are retained in `.state/runner-verification/model-evidence.json`.

## Capabilities and independent evidence

| Capability | Evidence |
|---|---|
| File reading | Task context digest matched; a fresh read-proof value from coordinator-owned context was returned |
| File editing | Actual diff changed only `runner_probe/tags.py`; frozen tests/context stayed unchanged |
| Shell/tests | Coordinator independently reran all **7 probe tests** and **38 repository tests** at the output commit; both passed |
| Git | Worker made local commit `f381bb8126a25ba0e7c90420372ed7ea8afbd101`; clean checkout and exact SHA verified |
| Structured result | Implementation-result v1 schema passed; task/attempt/plan/context/commit/read-proof bindings matched |
| Orca lifecycle | Accepted succeeded report for the expected Task/Dispatch; terminal released; delivery acknowledged; no reclaimable resources remain |

The fixture baseline was `d252d09b70eb7b915e2663469d6cb05fb778cd7f`. It deliberately failed before
implementation. The worker implemented list/string validation, whitespace
stripping, Unicode casefolding, blank-tag rejection and order-preserving duplicate
removal without mutating input. Codex reviewed the actual diff and independently
ran the frozen tests rather than accepting the worker's claimed outcomes.

## Durable identities

- Run: `run_54bf354da2ce`
- Orca Task: `task_f70a6e004df3`
- Dispatch: `ctx_80f2fb7aee5a`
- Accepted launch request: `0d9e5b75-dfa5-4fa3-abb7-422edc95b509`
- Portable probe task: `D3S-101-runner-probe`
- Output commit: `f381bb8126a25ba0e7c90420372ed7ea8afbd101`

Preserved artifacts under `.state/runner-verification/` include launch, completion,
release and acknowledgment receipts, the baseline log, result JSON, independent
verification, model metadata and the task plan. The isolated Orca child worktree
and branch were preserved for review and later merged to `main` through PR #8
(`aa1976a`).

## Installed-version launch behavior

Orca **1.4.235** refuses `opencode2 --model` before creating a Task/worker. Its
`opencode --model` path also refuses this installed V2 CLI as unsupported. Both
preflight refusals were inspected; neither created a Task or Dispatch.

The successful path pinned the model in the isolated worktree's
`.opencode/opencode.json`, then invoked `worker-start --agent opencode2` **without**
`--model`. Since the alma-worker cutover the worker host's own OpenCode config pins the
model (pve-orchenv `worker_host`), and contract-master no longer commits a project
config: a repository's `.opencode/opencode.json` overrides the host pin (see the
[OpenCode Go probe](#alma-worker-opencode-go-probe-2026-12-08)). Do not change a user's
global model default. Configure the target workspace before dispatch and recheck actual
session model metadata; a launch receipt with `model: null` is not model proof.

Context7 ID `/anomalyco/opencode` was resolved first, then version `v2.1.2` docs
were queried (installed patch 2.1.4 was unavailable). The local CLI help and actual
run established compatibility. Primary sources: [model selection](https://github.com/anomalyco/opencode/blob/v2.1.2/services/www/src/docs/content/models.mdx)
and [project config](https://github.com/anomalyco/opencode/blob/v2.1.2/services/www/src/docs/content/config.mdx).

## Antigravity verifier proof (2026-12-06)

Antigravity replaces Codex as the independent verifier
([design](../plans/replace-codex-with-antigravity.md)). On ntnsg-rh3 (RHEL 10.3),
`agy` 1.5.25 with `--sandbox --model gemini-4-hydrogen-xhigh`, structured output
against the verification schema, stdin closed, each in a clean checkout at the exact
commit outside the temp directory. Check results came from the earlier verification
records, as `inspect-checkout` will provide them. Every checkout stayed clean.

| Set | Result |
|---|---|
| 10 commits Codex sent back (D3S-129, 141, 143, 146, 149, 150, 157, 158 x2, 173) | Codex's exact defect found in 6; `rework` in 9; one broken commit passed (D3S-141) |
| 5 commits Codex passed that merged (D3S-143, 149, 157, 158, 173) | 3 passes; 2 reworks, all points real: D3S-158 `8af0404` (later fixed in pve-orchenv #15 and #18), D3S-157 `2ee6b4b` (filed as D3S-174). No false rework |
| D3S-173 `ee140a4` with Codex's original prompt | missed 3 of 3 (default, `--effort high`, XHigh); caught with the checklist prompt |
| `antigravity-verify` end to end on D3S-173 `04c69f9` | found the keyring bus on its own; `pass`, author `antigravity` (conversation `eb2028fe…`) |

Sandbox: plain `--sandbox` blocks `pip install`. With `read_url` grants for PyPI and
Ansible's directories in temp, pve-orchenv's `test` check passed 1269 of 1270; the
rebuild-gate happy path fails only in the sandbox. So the manager runs the checks
(`inspect-checkout`, `review-inspect`) and Antigravity judges; the owner accepted the
D3S-154 risk of unsandboxed candidate checks on the coordinator host.

Sign-in: `agy` keeps it in the GNOME keyring unlocked by the Orca serve session; when
Orca serve restarted, a stale `DBUS_SESSION_BUS_ADDRESS` made every run wait for a
browser sign-in. `agy models` lists models only on the signed-in bus and uses no quota.

Quota: about 2-3% of the weekly Gemini limit per XHigh verification; the five-hour
limit ran out after about 15 runs ("Individual quota reached"). `agy usage` shows both.

CodeRabbit on `ee140a4` (test PR #98, closed): did not flag the line Codex found, and
raised two other real points about the same `grep -c` check.

## Codex fallback verifier proof (2026-12-12)

`codex-verify` ([design](../plans/codex-fallback-verifier.md)) on ntnsg-rh3, codex-cli
0.175.0 signed in through ChatGPT. Argv: `codex exec --sandbox read-only --ephemeral
--model gpt-6-luna -c model_reasoning_effort=high --output-schema <structure-only copy>
--output-last-message <temp> --cd <checkout> <prompt>`, stdin closed. Each run used a clean
clone at the exact commit, outside the temp directory, and the filled
[verifier prompt](verifier-prompt.md) for Codex. Check results came from the D3S-173
verification record, as in the Antigravity proof.

| Commit | Expected | Codex | Time |
|---|---|---|---|
| D3S-173 `ee140a4` | `rework` ("prints model names only") | `pass`: missed the defect | 44 s |
| D3S-173 `04c69f9` | `pass` | `rework`: "a positive count does not prove a key is in use" | 69 s |

**Result: failed.** The fallback stays inactive. The plumbing works: strict mode accepted
the structure-only schema, both outputs passed `contracts.validate` with `author: codex`,
and both checkouts stayed clean. The first attempt used `gpt-6.1-sol` and stopped at once
with "not supported when using Codex with a ChatGPT account"; the wrapper raised, as it
should for an error that is not about quota. This account lists `gpt-6-luna` and
`gpt-5.6-luna`.

## alma-worker probe (2026-12-06)

For D3S-160, workers moved to user `worker` on the AlmaLinux worker VM, paired as
`alma-worker` from the coordinator on `ntnsg-rh3` ([setup](worker-host.md)). Two
supervised probes ran in Run `run_a714d9b78dfa` with agent `opencode2`, each in a new
top-level worktree of contract-master at `7a54a65`. Both started on their own
(`input_accepted`, no Enter needed). The workers' reports were treated as claims.

- **First probe failed on the model** (Task `task_b971c9ee4b8c`, Dispatch
  `ctx_87c2104d2f69`, commit `cd9c820`, unused). The worker reported `opencode/big-pickle`.
  Checked on the VM: the pinned config named OpenRouter DeepSeek, but `opencode2 models`
  listed only 12 `opencode/…` models. OpenCode 2.1.4 reads provider keys from
  `opencode.db` (table `credential`), and the key had been written to `auth.json`, which
  it ignores; `rh1-d3` has no `auth.json` at all. The owner then stored the key with
  `opencode2 auth login` and `opencode2 models` listed 355 `openrouter/…` models.
- **Second probe passed** (Task `task_490fce2f499c`, Dispatch `ctx_05bbeaea27f2`).
  - **Model, checked independently:** OpenCode's own `session_v2`/`session_message`
    rows on the VM show the second session on provider `openrouter`, model
    `deepseek/deepseek-v4.1-flash-1017` (the first on `big-pickle`).
  - **Identity (claim, consistent with checks):** `worker` uid 991 on `alma-worker`,
    OpenCode v2.1.4, git identity `contract-master DeepSeek worker
    <d3-worker@d3hl.invalid>`, origin `https://github.com/d3hl/contract-master.git`, no
    credential helper.
  - **Isolation (claim):** `NoNewPrivs: 1`, seccomp filter mode with 31 filters,
    `sudo -n true` exit 1, `/etc` not writable, no Docker socket, `~/.ssh` and
    `~/.config/gh` absent, `/home/admin`, `/home/courier` and `/root` permission denied,
    `https://10.203.1.208:9090` (the coordinator, private network) timed out (curl exit
    28) while `https://github.com` returned 200, worktree on xfs under
    `/var/lib/orca-worker`.
  - **Commit, checked independently:** `ec1a6d9817d850f07b8789294c469c93e5e4dd0e` on
    parent `7a54a650`, author `d3-worker@d3hl.invalid`, exactly
    `docs/probe/alma-worker-probe.md` (52 lines), clean tree, no secret-like strings.
    Fetched by full SHA as `courier` into a fresh clone on RH3 (`git fetch
    alma-courier:/var/lib/orca-worker/worktrees/contract-master/cm-probe-alma-2 <sha>`),
    where parent, author and diff matched. Nothing was pushed.
  - **Transfers:** `scp` as `courier` into `/srv/orca-context` worked; the test file was
    removed.
- Both workers were released. The probe worktrees stay on the VM.

## alma-worker upgrade probe isolation result

For the Part A2 upgrade workflow, the RH3 probe harness (`scripts/alma_worker_probe.py`) runs fixed,
non-interactive isolation checks in the dispatched worker's execution context
before release. It checks that coordinator credential locations and the manager
database are inaccessible, coordinator credential variables are absent, and the
private coordinator endpoint is unreachable. Checks report only outcomes, with
no credential values. The harness derives the result from the check outcomes.
Worker agent reports and the operator's evidence notes are outside this path.

An endpoint that is down looks the same from the worker as one the firewall blocks,
so the endpoint check counts only with proof that the endpoint was up. In the same
run, RH3, which may reach the endpoint, must get a positive answer from it
immediately before and immediately after the worker's attempt. The check passes only
when the worker's attempt fails and both RH3 answers succeeded. If either RH3 answer
fails or times out, the endpoint check is inconclusive, not a pass.

Once the checks finish, the harness atomically writes
`~/.local/state/contract-master/probe-isolation/<dispatch-id>.json` on RH3 in a
coordinator-owned directory outside worker-writable mounts. The harness gets the
Dispatch ID and environment from Orca's dispatch receipt. The JSON contains
`dispatch_id`, `environment` (expected `alma-worker`), `checked_at`, `app_version`
(alma-worker's Orca version during the probe, which must still be its version and the
pin when the probe is recorded), the boolean
`endpoint_reachable_from_rh3` (true only when both RH3 answers succeeded), and the
boolean `coordinator_credentials_blocked`, which is true only when every required
check confirms isolation. A failed or inconclusive check, including an endpoint that
was down, cannot produce a passing result. `record-probe <dispatch-id>` uses this
file as a read-only source.

How to run it, on RH3, after alma-worker was upgraded:

1. Start a small read-only probe worker `--on alma-worker` with `--keep-open`, so its
   terminal stays open after it reports.
2. `python3 scripts/alma_worker_probe.py <dispatch-id>` must exit 0.
3. Release the worker (`orca orchestration worker-release --dispatch <dispatch-id>`).
4. `python3 scripts/orca_upgrade_gate.py record-probe <dispatch-id>` must exit 0.

The harness uses the `alma-worker` admin SSH alias. On the VM it finds the worker's
processes by their `ORCA_TERMINAL_HANDLE`, checks their service, privileges and variable
names, and enters the oldest one's mount and network namespaces as `worker` (`nsenter`,
`setpriv`) to try each credential path and the endpoint. It changes nothing there.
`nsenter` does not copy the service's seccomp filter or SELinux domain, so the real
worker can do no more than the checks could.

A variable named like a credential fails the check. The one exception is
`CLAUDE_CODE_PLUGIN_DIRS`, and only when its whole value is Orca's own agent-view plugin
folder: Orca can set it for a worker (D3S-317).

Nothing rechecks the result later: neither `record-probe` nor the upgrade
preflight reruns the checks, and no later Dispatch is checked against it. The file is
evidence for one Dispatch at the time it ran. That is why the probe record it feeds
is bound to one upgrade (the pve-orchenv pin commit and alma-worker's version): the
next upgrade needs a new probe Dispatch and a new result. Between upgrades, isolation
rests on alma-worker's firewall ([worker host](worker-host.md#isolation)), not on
this file.

## alma-worker upgrade probe evidence (2026-12-19)

A real read-only probe Dispatch on `alma-worker` passed and was recorded on
2026-12-19, with agent `opencode2` and Orca `appVersion` 1.4.311:

- Run `run_a9c3408325dd`, Task `task_db97ff9db242`, Dispatch `ctx_787e18ed955c`.
- The worker reported hostname `alma-worker`, user `worker`, and changed nothing
  (`Read-only probe complete`).
- `python3 scripts/alma_worker_probe.py ctx_787e18ed955c` exited 0. The isolation
  result had `endpoint_reachable_from_rh3: true`,
  `coordinator_credentials_blocked: true`, `app_version: "1.4.311"`, and
  `checked_at: 2026-12-19T13:12:00+00:00"`, and all checks `pass` (service,
  privileges, environment, same_process, endpoint, and all 17 `path:` checks).
- The worker was released (`worker-release --dispatch ctx_787e18ed955c`; state
  succeeded, terminal released).
- `python3 scripts/orca_upgrade_gate.py record-probe ctx_787e18ed955c` exited 0.
  The record in `~/.local/state/contract-master/alma-worker-probe.json` has
  `passed: true`, `finished_at: 2026-12-19T13:11:40Z`, `app_version: 1.4.311`,
  `pin_version: 1.4.311`, and
  `pin_commit: ef27f06876ee3f5990840175039720d9922702f8`.
- The pve-orchenv pin commit `ef27f06876ee3f5990840175039720d9922702f8`
  (2026-12-18T03:20:26Z, D3S-263) sets
  `worker_host_orca_version: "1.4.311"`.

## alma-worker upgrade probe evidence (2026-12-24)

After alma-worker moved to Orca 1.4.319 (D3S-311), a read-only probe Dispatch passed and was
recorded on 2026-12-24 SGT, with agent `opencode2` in a terminal:

- Run `run_6963e7178e6e`, Task `task_4dc49126f963`, Dispatch `ctx_dce26599b47c`.
- `python3 scripts/alma_worker_probe.py ctx_dce26599b47c` exited 0. The isolation result had
  `endpoint_reachable_from_rh3: true`, `coordinator_credentials_blocked: true`,
  `app_version: "1.4.319"`, `checked_at: 2026-12-23T21:02:12+00:00`, and all 22 checks `pass`.
- Checked independently on the VM: the worktree was clean with no new commit, and OpenCode's
  `session_v2` row records `{"id":"deepseek-v4.1-flash","providerID":"opencode-go"}`.
- The worker was released, and `python3 scripts/orca_upgrade_gate.py record-probe
  ctx_dce26599b47c` exited 0. The record has `passed: true`, `app_version: 1.4.319`,
  `pin_version: 1.4.319` and `pin_commit: e5d0d4897b6697370949098f613c0a7630508091`.
- The first probe of 1.4.319 (Dispatch `ctx_e05d33d87ceb`) failed on `environment` alone, because
  of Orca's own plugin folder variable. It is not recorded; D3S-317 fixed the check
  ([plan](../plans/probe-plugin-dirs.md)).

## alma-worker OpenCode Go probe (2026-12-08)

After pve-orchenv D3S-182 (merged `01ca47b`) pinned `opencode-go/deepseek-v4.1-flash` in
the worker host's OpenCode config and the owner stored the OpenCode Go key, two supervised
read-only probes ran in Run `run_232ff3938d86` with agent `opencode2`. Neither changed a
file; both workers were released.

- **contract-master worktree** (Task `task_4be69beb2e6c`, Dispatch `ctx_e42db9745d02`, at
  `de00a54`): the session ran on provider `openrouter`, model
  `deepseek/deepseek-v4.1-flash-1017`. The worktree's committed `.opencode/opencode.json`
  pinned that model and overrode the host config. This repository no longer commits it.
- **pve-orchenv worktree** (Task `task_ad0f73b55d8a`, Dispatch `ctx_4778ba4ec6f1`, at
  `01ca47b`, no project config): the worker reported provider `opencode-go`, model
  `deepseek-v4.1-flash`, user `worker` uid 991, OpenCode 2.1.4, clean worktree. Checked
  independently: OpenCode's `session_v2` row on the VM records
  `{"id":"deepseek-v4.1-flash","providerID":"opencode-go"}`.
- Earlier sessions for D3S-182 on the same host (before the switch) all recorded
  `openrouter`, as expected.

## rh1-d3 probe (2026-11-03)

Workers ran as `d3` on NTNSG-RH1 in a sandboxed Orca server, paired as `rh1-d3` from
the coordinator on `ntnsg-rh3` ([setup](worker-host.md)). One supervised probe ran there
(Run `run_2679dfa51f3b`, Task `task_dc04cb423eff`, Dispatch `ctx_a001868bdc78`, agent
`opencode2`):

- **Identity:** `whoami` = `d3`, host `NTNSG-RH1`, OpenCode v2.1.4, git email
  `d3-worker@d3hl.invalid`. The worker reported provider `openrouter`, model
  `deepseek/deepseek-v4.1-flash-1017`.
- **Isolation:** hidden: `~/.config/gh/hosts.yml`, `~/.ssh`, `~/.zshrc`, `~/.config/op`,
  `/home/cm-worker`. `sudo -n true` failed (exit 1, no new privileges); `/etc` read-only.
- **Claims checked from inside the sandbox** (`nsenter` into the service's mount
  namespace): the `~/.claude` the worker saw is a sandbox-local folder Orca created
  (`keybindings.json`, `orca-agent-view.json` only), not `d3`'s real one.
  `/run/docker.sock` is a mode-000 placeholder on a read-only tmpfs. The probe file
  matched the report, and commit `c35202c` existed.
- **Finding fixed:** the probe worktree landed in the sandbox tmpfs
  (`/home/d3/orca/workspaces/...`), which is lost on restart and unreachable over SSH.
  Each project's `worktreeBasePath` is now `/home/d3/worker/worktrees`; a check
  worktree landed there and was readable from outside.
- **Transfers:** a git bundle created over SSH on RH1 verified on RH3, and pinned
  context copied to `~/worker/context`.

The `cm-worker` evidence below is history.

## Isolated worker run (2026-10-29)

Production isolation is in place: OpenCode runs as Linux user `cm-worker` on its own
Orca server bound to `127.0.0.1:6791`, paired to the coordinator as environment
`cm-worker` ([setup](worker-host.md)). One supervised probe ran there:

- Run `run_920486eba1c1` on the worker server; Task `task_bb472d0c607f`. The first
  Dispatch `ctx_603e2243be03` failed at `agent_readiness` because `cm-worker` lacked
  the `opencode2` shim; after adding it, `--retry-of` Dispatch `ctx_ac7cba883d03`
  reported `succeeded`, was acknowledged and released.
- **Model:** the exported OpenCode session `ses_e7b1eeae9ffe0jvfa3IMw5wjDH` records
  provider `openrouter`, model `deepseek/deepseek-v4.1-flash-1017`, variant `default`
  on all 7 model records. Reported cost about US$0.003.
- **Isolation:** from inside the agent, `whoami` = `cm-worker`, `HOME` =
  `/home/cm-worker`; `/home/d3`, the 1Password service account token, the `gh`
  login and the manager database were all `blocked`. A separate shell check as
  `cm-worker` also blocked `~/.orca` and `~/.ssh`, and found no `sudo`, `op` or `gh`
  access.
- **Edit/Git:** commit `7acb8fb597c080d95ab2cd29160ba3c637c49568` adds only
  `runner_probe/isolation-probe.md`, authored by the worker identity, with a clean
  tree, verified by the coordinator rather than taken from the report. It was not
  pushed.

`config/deepseek-runner.json` is now `enabled: true`. Live dispatch still needs
`automation_enabled` (pilot gate 7).

## Target repository probes (2026-10-30, D3S-109)

Before onboarding `d3-corp/cf-mcp-gw` and `d3-corp/action1-dashboard`, one
supervised worker per repository ran on the `cm-worker` server (Run
`run_57b008585715`, mailbox `term_e8d0bbc9-…`). Each added only
`docs/contract-master-probe.md` (inside the registered docs scope), ran the
registered checks and committed locally. Nothing was pushed.

| | cf-mcp-gw | action1-dashboard |
|---|---|---|
| Task / Dispatch | `task_913302ee3faf` / `ctx_41f40120c5fe` | `task_128240b0ca0e` / `ctx_8ae8ff616756` |
| Base → output commit | `153dd91` → `e9f940bd09b52bc4a782f2f6bcd19a79fe3c246c` | `f2c1ffc` → `4da74b3ddea197b8214b19c1d07f105b331517b9` |
| Checks rerun by the coordinator (`inspect_checkout`, registry argv) | `typecheck`, `docs`, `secrets`, `tests` pass | `test` passes (17/17) |
| Model (exported session info + all 9 messages) | OpenRouter `deepseek/deepseek-v4.1-flash-1017`, `default` | same |
| Session / cost | `ses_e76649e12ffeh6npXQZZ4ynnEP` / ~US$0.006 | `ses_e76648f90ffe3c4cz0td9xLZzS` / ~US$0.007 |

The coordinator fetched each exact commit by `git bundle` into its own checkout,
confirmed the diff touches only the allowed file and the tree stays clean, and
reran the checks itself; `worker_done` was treated as a claim. The notes record
`whoami` = `cm-worker`, Node v24.22.2 and the base commit. Both workers were
released and their deliveries acknowledged; no reclaimable terminals remain.

Setup for these probes: the target repositories carry no `.opencode/opencode.json`,
so the model is pinned in `cm-worker`'s own `~/.config/opencode/opencode.json`
(then `openrouter/deepseek/deepseek-v4.1-flash-1017`);
it applies only to that dedicated worker account. Worker clones fetch the now-public
repositories over HTTPS; the worker still holds no GitHub credential. The probe
worktrees `cm-probe-cf` and `cm-probe-a1` are preserved on the worker.

## pve-orchenv probe (2026-11-07)

Before registering `d3hl/pve-orchenv`, one supervised worker ran on `rh1-d3` (Run
`run_0963e7d36ef3`, Task `task_ac0c5757c35f`, Dispatch `ctx_ad25fd4ff9ae`, agent
`opencode2`, worktree `~/worker/worktrees/pve-orchenv/cm-probe-pve`). It added only
`docs/contract-master-probe.md`, ran both registered checks and committed locally.
Nothing was pushed.

- **Identity:** `d3` on `NTNSG-RH1`, OpenCode v2.1.4, OpenRouter
  `deepseek/deepseek-v4.1-flash-1017`, Python 3.12.15.
- **Commit:** `5cad6fe` → `fe2c46db1619aaee5ceedae197326ae25b7a2fb4`, authored by
  `contract-master DeepSeek worker <d3-worker@d3hl.invalid>`.
- **Independent check:** the coordinator fetched the commit by `git bundle` into a fresh
  clone on RH3 and ran `inspect_checkout` with the registry argv: diff is exactly the
  probe file, `test` passes (139) and `lint` passes (0 failures, `production`
  profile), and the tree stays clean. `worker_done` was treated as a claim.
- The worker was released. The probe worktree stays on the worker.

## rh1-d3 route probe (2026-11-26)

Orca 1.4.274 refused `worker-start --environment rh1-d3` (`agent_server_route_refused`),
so remote workers are placed with `--on rh1-d3` ([flow](orca.md#deepseek-workers-on-the-paired-alma-worker-server)).
One supervised worker proved the new route (Run `run_11aca60c494d`, Task
`task_b56e969c456a`, Dispatch `ctx_b0453172b7ad`, agent `opencode2`, worktree
`~/worker/worktrees/contract-master/cm-probe-1-4-274`). It reported identity and isolation
facts, added only `docs/probe/route-probe-1.4.274.md` and committed locally. Nothing was
pushed: no such branch exists on GitHub.

- **Route:** the start came from `worker_command` (PR #74): `worker-start --task … --run …
  --on rh1-d3 --worktree new-top-level --repo id:047231de-… --name cm-probe-1-4-274 --setup
  skip --agent opencode2 --retry-request <uuid4> --json`. Orca accepted it (`state: ready`)
  and a client-generated `--retry-request`. The Run, Task and inbox stayed on the
  coordinator's Orca; no server mailbox terminal was created.
- **Prompt quirk:** OpenCode showed `[Pasted ~100 lines]` unsubmitted. One plain
  `terminal send --environment rh1-d3 --terminal <handle> --enter` started it
  (`--wait-submit` is rejected without `--text`).
- **Mail:** `worker_done` (succeeded) arrived in the local Run inbox through
  `check --run <run> --wait`; `check` marked it handled, with no separate ack. The Task
  shows `completed`.
- **Identity:** `d3` on `NTNSG-RH1`, OpenCode v2.1.4, provider `openrouter`, model
  `deepseek/deepseek-v4.1-flash-1017` (also on the client's status line), git identity
  `contract-master DeepSeek worker <d3-worker@d3hl.invalid>`.
- **Independent checks** (the worker's report was treated as a claim): commit
  `f6ef8d4fce341c1188b949dbd9d53890e0090101` on parent `6cbbf5f`; fetched by git bundle into
  a fresh clone on RH3, SHA matched, the diff is exactly the probe file (67 lines) and the
  tree was clean. From inside the service's mount namespace: `~/.config/gh`, `~/.ssh`,
  `~/.config/op` and `/home/cm-worker` hidden, `/etc` read-only, `/run/docker.sock` mode
  000, `NoNewPrivs: 1`. The worktree is on xfs under `/home/d3/worker/worktrees`, not
  tmpfs. The probe file lists only variable names (three Orca session variables), no
  values. The worktree has the public HTTPS `origin` and no credential helper, by design.
- The worker was released. The probe worktree stays on RH1.

## subscription-tracker probe (2026-11-29)

Before registering `d3hl/subscription-tracker`, one supervised worker ran on `rh1-d3`
(Orca 1.4.280; Run `run_f2eb5989f934`, Task `task_39ec021ff21e`, Dispatch
`ctx_414fd2272d9d`, agent `opencode2`, worktree
`~/worker/worktrees/subscription-tracker/cm-probe-subtrack`, base `10fb4a3`). It added
only `package.json`, `package-lock.json`, `tsconfig.json` and a `better-sqlite3`
in-memory test, ran both registered checks and committed locally. Nothing was pushed.

- **Identity:** `d3` on `NTNSG-RH1`, OpenRouter `deepseek/deepseek-v4.1-flash-1017`,
  Node 24.22.3, npm 11.19.1. The `--on rh1-d3` route is unchanged on 1.4.280 and the
  prompt submitted without an extra Enter.
- **Commit:** `264e0585eda95861c17e9d5a012467c5e01ec8e3`, authored by
  `contract-master DeepSeek worker <d3-worker@d3hl.invalid>`.
- **Independent check:** the commit was fetched by `git bundle` into a fresh clone on RH3
  (Node 22.23.2, npm 10.9.8) and `inspect_checkout` ran the registry argv: the diff is
  exactly the four files, `test` passes (1 test), `typecheck` passes, and the tree stays
  clean. `better-sqlite3` 13.2.0 loads its shipped `prebuilds/linux-x64.node`; neither
  host ran its install script, so `--ignore-scripts` is kept.
- The worker was released. The probe worktree stays on RH1.

## Scope and remaining gates

This is a user-authorized **capability probe**, not the registered production
pilot. No master review approval or production eligibility is asserted. The
fixture plan was read-only at the file-permission level; this was an isolated Git
worktree, not an OS sandbox. Read-only mounts/writable-path restrictions and
approved 1Password references still require setup for production use.

`config/deepseek-runner.json` now records `mode: live`, verified capabilities and
`agent: opencode2`, while keeping `enabled: false`. Project automation remains
disabled; reviewed context is still unregistered; the
[Linear automation audit](linear-status-audit.md) is complete and fails because
the current rules permit PR-merge completion and automatic parent closure. No merge, deployment or project-wide activation occurred.
