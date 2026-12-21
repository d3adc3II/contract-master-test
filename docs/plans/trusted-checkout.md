# Pull the trusted-checkout proof into governance (D3S-291)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-291](https://linear.app/d3space/issue/D3S-291). Design agreed with the owner in chat on
2026-12-21 (architecture review, candidate 5). The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

1. **The trusted-checkout proof lives in the CLI.** `clean_checkout`, `checkout_head` and
   `trusted_checkout` sit in `contract_master/__main__.py`, not in `governance.py`. Callers can
   skip or drift from the proof: `review_gap` duplicates `checkout_head` line for line, and
   `review_refresh` skips the own-`config/registry.json` check.
2. **Governance operations split across two shapes.** `refresh` and `merge` are methods on
   `Governance`, while `scan` and `gaps` are module-level functions taking `(engine, get,
   registry, ...)` plus a caller-assembled `root_ok` or `head`. `merge` also asks callers for
   `read_base_tip` and relies on them to prove the checkout first.
3. **`preflight_steps` fakes CLI arguments.** Because the proof lives in CLI `review_*`
   functions, `preflight_steps` builds fake `argparse.Namespace` objects to reuse them and
   manually re-reads `config/registry.json` after `refresh`. Tests end up patching CLI helpers.
4. **Post-merge crash deadlock.** If `review-merge` crashes after GitHub merges a governance PR
   and before `merge_receipt` is saved, `HEAD` stays behind remote `base_tip`. `review-refresh`
   refuses to fast-forward without a receipt, so an unconditional `HEAD == base_tip` check in
   `review-merge` blocks recovery.

## Design

- **Glossary (`GLOSSARY.md`)**: define **Trusted checkout** — a clean **Home Repo** checkout
  whose own `config/registry.json` is in use and whose `HEAD` matches every governance
  repository's remote base-branch tip.
- **Checkout seam (`governance.Checkout`)**:
  `Checkout(root, registry_path=None, git_runner=git_run)` defaults `registry_path` to
  `Path(root) / REGISTRY_PATH` and exposes `head(command)` (proves `registry_path` resolves to
  `root / config/registry.json`, tracked files are clean, and reads `HEAD`), `git(*args)`, and
  `read_registry()`. Pure scan/gap/merge tests inject a minimal `FakeCheckout` at this seam;
  checkout-proof and refresh tests run against temp Git repos via `Checkout`.
- **Deepened `Governance`**:
  `Governance(store, registry, clock=time.time, lease=None, checkout=None)`. All four
  checkout-bound methods fail closed with `ContractError` when `checkout is None`:
  - `refresh()`: checks lease and verifies clean checkout + own `config/registry.json` via
    `checkout.head("review-refresh")`, checks enabled governance repos and current branch,
    fast-forwards only to a recorded governance merge commit, and reloads
    `self.registry = self.checkout.read_registry()`.
  - `gaps(get)`: verifies `checkout.head("review-gap")` and records gap state.
  - `scan(get)`: verifies `checkout.head("review-scan")`, checks `tip == head` for every
    governed repository (removing `root_ok`), and scans governed and dependency-review repos.
  - `merge(key, app, get, clock=time.monotonic, sleep=time.sleep)`: drops caller-supplied
    `read_base_tip` (reads it via `github.RepoReads`) and enforces the live-merge sequence in
    order:
    1. Load `awaiting_merge` record.
    2. Check `policy(self.registry, record["repo"])` — if refused, fall back to read-only
       `recover` without touching activation gates, checkout, or `app`.
    3. If the policy digest changed and `merge_attempted(record)` is true, fall back to
       read-only `_reconcile`.
    4. Check activation gates (`automation_enabled`, `merge_gate_audited`,
       `github_app.problems`).
    5. Prove **Trusted checkout** (`HEAD == base_tip` of every governed repo) — if
       `merge_attempted(record)` is true and `HEAD` is behind `base_tip`, fall back to
       read-only `_reconcile` so crash recovery cannot deadlock while never allowing an
       untrusted write or skipping `_require_checkout`.
    6. If the policy digest changed (and no merge was attempted), withdraw to `ineligible`
       only now that the checkout is proven trusted.
    7. Open `app` lazily (`app(repo)` if callable, else `app`) and run `merging.run` +
       `_reconcile`.
- **Thin CLI & `preflight`**:
  Delete `clean_checkout`, `checkout_head`, `trusted_checkout`, `review_refresh`, `review_gap`,
  and `review_scan` from `__main__.py`. `Call.governance()` wires
  `Checkout(ROOT, self.args.registry)`. `review_merge` handles `--live` dry-run only.
  `preflight.run(lease_api, steps, hold)` is unchanged; `preflight_steps` shares one
  `Governance` per lease across `refresh` -> `gaps` -> `scan` with no fake `argparse.Namespace`.

## Rejected

- **Per-method `checkout` argument**: makes `refresh` reloading `self.registry` awkward and
  forces every caller to pass `checkout` repeatedly, whereas `Governance` is already scoped to
  one command or preflight lease.
- **Keeping activation gates in `__main__.py`**: policy-disabled `recover` must run before
  activation gates and before opening `RepoApp`, so splitting them across `__main__.py` and
  `governance.py` would either break disabled-block recovery or leave policy checks in the CLI.
- **Reshaping `preflight.run`'s `steps` interface**: `preflight.py` already has a clean seam
  tested independently of Git, Linear and GitHub; only `preflight_steps` in `__main__.py`
  needed cleanup.

## Not in this change

Follow-up issue module extraction (candidate 4), store query consolidation (candidate 6), and
`preflight.run`'s `steps` interface.
