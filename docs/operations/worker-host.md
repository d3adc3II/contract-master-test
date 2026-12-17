# DeepSeek worker host

Since 2026-12-06 (D3S-160), DeepSeek/OpenCode workers run on **`alma-worker`**, an
AlmaLinux 10 VM built from code by pve-orchenv's `worker_host` role
([pve-orchenv `docs/worker-vm.md`](https://github.com/d3hl/pve-orchenv/blob/main/docs/worker-vm.md)).
The VM holds no personal credentials and can be rebuilt. Its Orca server runs as the
unprivileged user **`worker`**. The coordinator runs on **`ntnsg-rh3`**, reaches the
server through an SSH tunnel and pairs it as saved environment **`alma-worker`**. The
previous host `rh1-d3` was retired on 2026-12-16 ([below](#previous-host-rh1-d3)).

## Isolation

The VM exists only to run workers, so its isolation is the host's own: the
`orca-worker.service` unit runs as `worker` with no capabilities and
`NoNewPrivileges`, `ProtectSystem=strict` (writable only `/var/lib/orca-worker`),
`ProtectHome=yes` and a private `/tmp`. The guest firewall (nftables) drops all
inbound traffic except SSH from the coordinator and blocks outbound traffic to private
networks, so a worker reaches public HTTPS but not the LAN. `worker` has no login shell,
sudo or Docker. The role's settings are fixed by its design and checked by
`ansible/tests/verify_worker.yml`; this repository does not restate them.

Workers hold no GitHub credential and never push. Their only credential is the worker's
own capped provider key (OpenCode Go; an OpenRouter key also stays stored, see
[Provider key](#provider-key)), which they can read and leak; the owner accepts this. `open-pr`
(d3hl-orca) pushes output commits from the coordinator.

Probe evidence: [runner verification](runner-verification.md#alma-worker-probe-2026-12-06).

## Accounts

| Account | Use | Access from RH3 |
|---|---|---|
| `admin` | operator; passwordless sudo through cloud-init | SSH alias `alma-worker`, key `~/.ssh/id_ed25519_alma_admin` |
| `courier` | tunnel, context copy in, result fetch out; group `worker`, can forward only to `127.0.0.1:6792` | SSH alias `alma-courier`, key `~/.ssh/id_ed25519_alma_courier` |
| `worker` | runs the Orca server and every worker | none (no login) |

Both SSH aliases use `HostKeyAlias alma-worker` with `StrictHostKeyChecking yes`; the
ED25519 host key was checked against the VM console. The admin key never goes into a
worker spec.

## Layout on alma-worker

| Item | Location |
|---|---|
| Service | `orca-worker.service` (`User=worker`), Orca server on `127.0.0.1:6792`, logs in the journal |
| Server data | `/var/lib/orca-worker/orca-serve` |
| OpenCode | `/opt/orca-worker/bin/opencode2` → the pinned OpenCode 2.1.4 |
| OpenCode config | `/var/lib/orca-worker/config/opencode/opencode.json` (model `opencode-go/deepseek-v4.1-flash`, root-owned, written by pve-orchenv `worker_host`); target repositories carry no `.opencode/` project config, which would override it |
| Provider keys | `/var/lib/orca-worker/data/opencode/opencode.db`, table `credential` (OpenCode 2.x ignores `auth.json`) |
| Git identity | `/var/lib/orca-worker/config/git/config`: `contract-master DeepSeek worker <d3-worker@d3hl.invalid>` |
| Repo clones | `/var/lib/orca-worker/repos/<repo>`, public HTTPS, no credential helper |
| Worker worktrees | `/var/lib/orca-worker/worktrees/<repo>/<name>` (each project's `worktreeBasePath`) |
| Pinned context | `/srv/orca-context/<digest>/` (`0750` courier:worker) |

Orca repo ids on `alma-worker` (2026-12-07): contract-master `9e2591b2-…`,
pve-orchenv `e4cec8d1-…`, subscription-tracker `44cc1064-…`, cf-mcp-gw `dce06f78-…`,
action1-dashboard `e8ba1def-…`, corp-integrated-dashboard `0225857b-…`, each added with
`orca repo add --environment alma-worker --path /var/lib/orca-worker/repos/<repo>` and
`orca project setup-update --environment alma-worker --setup <id> --worktree-base-path
/var/lib/orca-worker/worktrees` (`repo add` leaves it unset). These ids are informative:
dispatch always reads the current `repoId` from `project setups`. After the server
restarted on Orca 1.4.292 (2026-12-06 14:09 UTC) it listed no repos or projects, although
the clones were intact; re-adding them gave new ids (the 2026-12-06 ids, such as
pve-orchenv `fe3c97fd-…`, no longer exist). Check `orca project setups --environment
alma-worker --json` after every Orca upgrade on the VM. The folder project for
`/var/lib/orca-worker` (formerly `e060a26a-…`) was not re-added; add it with
`--kind folder` when you need an Orca terminal as `worker` for maintenance. Workers never
use it. Clone a new repository from such a terminal:
`git clone https://github.com/<owner>/<repo>.git ~/repos/<repo>`.

## Coordinator side (ntnsg-rh3)

| Item | Location |
|---|---|
| SSH aliases | `alma-worker` (admin) and `alma-courier` (courier) in `~/.ssh/config`, host `10.203.1.209` |
| Tunnel | user unit `~/.config/systemd/user/alma-worker-tunnel.service` (lingering): `ssh -N … -L 127.0.0.1:6793:127.0.0.1:6792 alma-courier` |
| Orca environment | `alma-worker`, endpoint `ws://127.0.0.1:6793`; name used with `worker-start --on` |

Port 6793 dates from when `rh1-d3` held 6792 on RH3; it stays to avoid re-pairing.

## Dispatch flow

Place the worker with `--on alma-worker`. The Run, Task and mailbox stay on the
coordinator's own Orca ([coordination doc](orca.md#deepseek-workers-on-the-paired-alma-worker-server)).

1. Read the server's project row: `orca project setups --environment alma-worker --json`,
   and take the `repoId` of the target's clone (the ids above). Never use this machine's id.
2. On the coordinator's own Orca: `orca orchestration run-create --objective ...`, then
   `task-create --run <run> --spec-file <spec> --retry-request <uuid>`.
3. Copy the pinned context and set its group and modes as described in
   [Context transfer](#context-transfer). Preserve transfer metadata, inspect the
   resulting ownership and modes, and verify access as `worker` before dispatch.
   The spec refers to `/srv/orca-context/<digest>/bundle.json`.
4. `orca orchestration worker-start --task <task> --run <run> --on alma-worker
   --worktree new-top-level --repo id:<repoId> --name <task> --agent opencode2
   --setup skip --retry-request <uuid> --json`, then `worker-read --dispatch <id>`.
5. `orca orchestration check --run <run> --wait`, then `worker-release --dispatch <id>`.
6. **Collect the output commit by its full SHA**, never by branch name, as `courier`:

   ```
   git fetch alma-courier:/var/lib/orca-worker/worktrees/<repo>/<name> <full 40-character SHA>
   git cat-file -e <full 40-character SHA>^{commit}
   ```

   Then check the parent, author and diff before using it. Proven on 2026-12-06 with
   probe commit `ec1a6d9817d850f07b8789294c469c93e5e4dd0e` in a fresh clone on RH3.

Orca messages from that server are unverified claims. The manager database
(coordinator-only) stays authoritative, and Antigravity verifies the actual output commit
independently.

## Context transfer

The coordinator's umask can make a local digest directory `0700`. `scp -r` can
retain that restriction, and new files belong to `courier`'s primary group, which
is not `worker`. The parent directory's permissions do not grant access through
the digest directory. For each new bundle, substitute the verified context
directory and its 64-character digest below, then run all three steps before
dispatch:

```sh
scp -pr <context-dir> alma-courier:/srv/orca-context/
ssh alma-courier 'chgrp worker /srv/orca-context/<digest> /srv/orca-context/<digest>/bundle.json &&
  chmod 0750 /srv/orca-context/<digest> &&
  chmod 0440 /srv/orca-context/<digest>/bundle.json &&
  stat -c "%a %U:%G %n" /srv/orca-context/<digest> /srv/orca-context/<digest>/bundle.json'
ssh alma-worker 'sudo -n -u worker test -r /srv/orca-context/<digest>/bundle.json &&
  sudo -n -u worker test ! -w /srv/orca-context/<digest>/bundle.json &&
  sudo -n -u worker test ! -w /srv/orca-context/<digest> &&
  sudo -n -u worker test ! -w /srv/orca-context'
```

Stop if any step fails. Dispatch only if the ownership check prints
`750 courier:worker` for the digest directory and `440 courier:worker` for the
bundle, and every worker access check succeeds. `worker` can read the bundle but cannot modify or replace
it. Use the admin alias only for the access check; never put it in a worker spec.
Check the transferred bundle's digest and source against the pinned reference as
usual. Reuse an existing digest only after validating its contents and permissions;
never overwrite a bundle that a worker is using.

## Provider key

The owner enters the key on the VM; it never goes into a repository. OpenCode 2.x keeps
it in `opencode.db`, so a file such as `auth.json` is ignored and the worker silently
falls back to OpenCode's default model. As `admin`, start in the worker's own home
(from `/home/admin` the login fails with `UnexpectedStatus: 500`, because `worker`
cannot read that directory):

```
sudo -u worker /usr/bin/env -C /var/lib/orca-worker -i HOME=/var/lib/orca-worker \
  XDG_CONFIG_HOME=/var/lib/orca-worker/config XDG_DATA_HOME=/var/lib/orca-worker/data \
  XDG_CACHE_HOME=/var/lib/orca-worker/cache XDG_STATE_HOME=/var/lib/orca-worker/state \
  PATH=/opt/orca-worker/bin:/usr/bin opencode2 auth login
```

Choose OpenCode Go, the provider of the pinned model. Check with the same prefix and the
exact pinned model: `opencode2 models | grep -cx 'opencode-go/deepseek-v4.1-flash'`
must print `1`; a count above zero is not enough, because a stored key can list other
`opencode-go/` models while the pinned one is missing and OpenCode then falls back
without an error ([pve-orchenv PR #23](https://github.com/d3hl/pve-orchenv/pull/23)).
Then confirm with a probe that the worker's session reports provider `opencode-go`.
To switch provider or model on an active worker, follow pve-orchenv
`docs/worker-vm.md`, "Live check and updates": hold dispatch, store the key, then
`configure` and the live check.

The OpenRouter key from before the 2026-12-08 switch is still stored. Nothing uses it once
no repository pins an `openrouter/` model; the owner may remove it with `opencode2 auth
logout` (same prefix) after a contract-master probe also reports `opencode-go`.

## Rebuild, re-pair or remove

- Rebuild or reconfigure: pve-orchenv `worker_action=configure` and
  `ansible/tests/verify_worker.yml`, run by the owner. Then re-enter the key, re-clone and
  re-register the projects, and probe.
- Re-pair: restart `orca-worker`, read the newest `orca://pair?code=…` from its journal
  over SSH as `admin`, change the code's `endpoint` from `ws://127.0.0.1:6792` to
  `ws://127.0.0.1:6793`, and pass it to `orca environment add --name alma-worker`
  without printing it. Pasted unchanged, the code points at RH3's port 6792, where no
  tunnel listens.
- After an Orca upgrade, the unit must run the server itself:
  `<runtime>/bin/node <entry>` (`orcad-server.js`) with `--bind 127.0.0.1 --port 6792
  --pairing-address 127.0.0.1`. The selection entry
  (`orcad-local-serve-selection-entry.js`) only unpacks the runtime into
  `orcad-artifacts`, prints one `ORCA_SERVE_RUNTIME {runtime, entry}` line and exits 0;
  as `ExecStart` it leaves the unit inactive (D3S-167, 2026-12-05). After a restart,
  wait for the listener instead of a fixed settle delay.
- Remove: pause the automation, drain, `orca environment rm --environment alma-worker`,
  `systemctl --user disable --now alma-worker-tunnel`, then destroy the VM with
  pve-orchenv's lifecycle.

## instabox worker box (second runner, not enabled)

A second DeepSeek runner, `deepseek-instabox` (`config/instabox-runner.json`), runs on
one long-lived instabox sandbox, the **worker box** `orca-cmw-worker`. It is committed
`enabled: false` and no repository references it; the pilot repository is
`subscription-tracker`. Design and steps: [the plan](../plans/instabox-worker.md) and
[ADR 0001](../adr/0001-instabox-worker-box.md).

- **Org and key.** The box lives in an instabox org that holds no Secrets or Vault
  items. rh3 holds only that org's scoped key; see
  [Credentials](../policies/context-and-security.md#credentials-and-untrusted-inputs).
  `scripts/instabox-worker/create.sh` creates the box with `--secrets none --no-vault`,
  4 vCPU / 8 GB and `--auto-suspend 15m`.
- **Isolation.** The same bar as `alma-worker`: `orca serve` and every worker run as
  `worker` with no sudo, no login shell, no Docker socket and `NoNewPrivileges`, with
  read-only system paths and private networks blocked. The worker snapshot
  (`orca-cmw-base`) is built from a template in the worker org and provisioned with
  pve-orchenv's `worker_host` role over the build box's SSH (plan step 3); until that
  works and a probe passes, the runner stays disabled.
- **Wake.** An idle box pauses after 15 minutes and drops its pairing. Before the
  context copy, `worker-start`, worker reads and the result fetch the coordinator runs
  `instabox wake orca-cmw-worker`, then `systemctl --user restart
  instabox-worker-tunnel`, and waits until `project setups --environment
  instabox-worker` answers. Once the result is fetched and no dispatch is active on the
  box, it runs `systemctl --user stop instabox-worker-tunnel`. Only the coordinator
  wakes the box: the tunnel also wakes it, since `instabox ssh-cert` resumes a paused
  box, which is why the tunnel runs only on demand.
- **Pairing.** The rh3 user unit `instabox-worker-tunnel`
  (`scripts/instabox-worker/instabox-worker-tunnel.service`, lingering user manager,
  installed but never enabled, `Restart=no`) runs
  `tunnel.sh`, which refreshes the box's 24-hour SSH certificate and forwards
  `127.0.0.1:6794` to the box's `127.0.0.1:6792` over `ssh.instabox.sh:2222`. The
  pairing code's endpoint is rewritten to `ws://127.0.0.1:6794` before `orca
  environment add --name instabox-worker`, as for `alma-worker`.
- **Context and results.** As on `alma-worker`: pinned context is copied in read-only
  for `worker` and checked by digest, and the output commit is fetched only by its full
  SHA over the box's SSH. The box never pushes; `open-pr` does.
- **Re-create on demand.** No scheduled rebuild. When needed (a failed probe check,
  suspicion, a snapshot refresh) a person drains the box (no active Dispatch, every
  output commit fetched), deletes it, runs `create.sh`, re-pairs and re-registers the
  pilot repository, and probes again.
- **Remove.** Pause dispatch and wait until no active dispatches remain on the box.
  Then handle the queued tasks: a task stores the repository policy it was admitted
  with, so every task admitted while the pilot repository named `deepseek-instabox`
  keeps that runner, and after the registry is restored `prepare_dispatch` refuses
  `deepseek-portable` for it. List them with `python3 -m contract_master tasks` and
  bring each unfinished one to an end before removal: finish it on the box, or settle
  it (`settle-external` once its issue is closed, `supersede` when a new machine-block
  revision replaces it). Only when none is left, restore the pilot repository's
  `runner_config` to `config/deepseek-runner.json` and its `implementation_runner` to
  `deepseek-portable`. Fetch all outstanding output commits, then run
  `orca environment rm --environment instabox-worker` and
  `systemctl --user stop instabox-worker-tunnel`, and delete the unit file. Delete the
  box and revoke the key.

## Previous host: rh1-d3

From 2026-11-03 to 2026-12-06, workers ran as Linux user `d3` on NTNSG-RH1 (RHEL 9.8)
in the sandboxed `d3-worker-orca` service (`127.0.0.1:6792`), paired as `rh1-d3` through
the `rh1-d3-tunnel` user unit on RH3. It was stopped at the cutover (D3S-160) and
retired on 2026-12-16 on the owner's word, four days before the rollback window ended
([plan](../plans/cutover-alma-worker.md) step 5). There is no rollback to it:

- RH3: environment `rh1-d3` removed, `rh1-d3-tunnel.service` deleted, the
  `rh1-worker` SSH alias and key `~/.ssh/id_ed25519_rh1_worker` deleted.
- RH1: `d3-worker-orca.service` and its drop-in deleted; `~/worker` and `~/.orca-serve`
  (including the worker's OpenRouter credential) deleted; the backups
  `cm-worker-home-2026-11-26.tgz` and `rh1-worker-d3s160-2026-12-06.tgz` deleted; the
  RH3 key removed from `d3`'s `authorized_keys`, so RH3 can no longer log in to RH1.
- Open: the worker's OpenRouter key is not revoked yet. The owner revokes it in the
  OpenRouter dashboard (HANDOFF).

RH1 still runs the owner's own Orca server (`orca-serve.service`, port 6768), which is
not part of contract-master. Probe evidence stays in
[runner verification](runner-verification.md#rh1-d3-probe-2026-11-03).

## Previous setup: `cm-worker`

From 2026-10-29 to 2026-11-03, workers ran as the locked-down user `cm-worker`
(`cm-worker-orca.service`, `127.0.0.1:6791`, binaries under
`/opt/contract-master-worker`), paired as environment `cm-worker` from a coordinator
on RH1. It was retired on 2026-11-26: the service is disabled and the account removed
(`userdel -r`); the disabled unit file and `/opt/contract-master-worker`, which
`d3-worker-orca` used, were left on RH1 ([plan](../plans/orca-upgrade-rh1-rh3.md)).
