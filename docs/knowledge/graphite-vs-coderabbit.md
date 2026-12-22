# Graphite as a replacement for CodeRabbit

Read on 2026-12-22; every external URL below was read on that date. Source links are
knowledge references, not execution authority. Lines marked **Inference** are
conclusions, not statements by a source. "Observed" means read from GitHub's API on real
pull requests.

## Short answer

**Keep CodeRabbit; do not replace it, and do not start a trial yet.** First fix the fact
that CodeRabbit has mostly stopped reviewing this repository.

- **CodeRabbit is mostly silent here now.** Since PR #191 (2026-12-19), 1 of 23 PRs
  (#209) was reviewed, with no findings. 21 carry "This repository does not receive automatic reviews
  because it has fewer than 10 stars" and #201 was skipped for another reason
  (observed, [PR #212](https://github.com/d3hl/contract-master/pull/212); the repo has
  0 stars). CodeRabbit documents this and the free remedy: comment
  `@coderabbitai review` or tick **Trigger review**
  ([plans](https://docs.coderabbit.ai/management/plans)).
- **Graphite costs money here and found far less in the one independent test.** Its free
  tier covers personal repositories only; this repo belongs to an organization. It is
  $20 or $40 per user per month, and I found no open-source offer
  ([pricing](https://graphite.com/pricing),
  [plans](https://graphite.com/docs/billing-plans)). In Martian's open benchmark it
  matched about 7% of the known issues, CodeRabbit about 60%
  ([Review quality](#review-quality)).
- **Graphite's completion signal is good but has gaps.** It posts a check run per
  reviewed commit, but some heads get none at all
  ([behaviour](#behaviour-on-github)).

A side-by-side trial becomes worth it if CodeRabbit's noise, or the manual trigger,
proves unworkable. Graphite's Team trial is free for 30 days
([plans](https://graphite.com/docs/billing-plans)).

## The product today

- The reviewer is **Graphite Agent**, feature name **AI reviews**
  ([docs](https://graphite.com/docs/ai-reviews)). Earlier names: Graphite Reviewer,
  then Diamond ([blog index](https://graphite.com/blog); the bot's own messages still
  link to `diamond` pages).
- Cursor announced on 2025-12-19 that it would acquire Graphite, and that Graphite
  "will continue to operate independently with the same team and product"
  ([Cursor](https://cursor.com/blog/graphite)).
- SpaceX completed its acquisition of Cursor on 2026-08-14
  ([Cursor](https://cursor.com/blog/joining-spacex)).
- I found no announced shutdown or migration of Graphite's reviewer.
- **Inference:** the product's future is a real risk. Its owner has changed twice in a
  year and sells its own reviewer, [Bugbot](https://cursor.com/bugbot). Graphite's
  newest blog post is dated 2026-04-01.

## Behaviour on GitHub

No Graphite page I read specifies the GitHub-side behaviour. Except where a doc is
cited, this is observed on public PRs: 71 check runs on 29 PRs in one sample
and about 90 in a second. It is not a vendor promise.

| Point | Behaviour |
|---|---|
| Bot login | `graphite-app[bot]`, app slug `graphite-app` |
| Check run | `Graphite / AI Reviews`, attached to the reviewed commit |
| Findings | A formal review in state `COMMENTED` with an **empty body**, plus inline comments ([example](https://github.com/getarcaneapp/arcane/pull/5757)) |
| Issue comments | None for AI review (Graphite Automations post their own) |
| Nothing found | No review and no comment. Check `success`, "AI review ran and left 0 comments" |
| Re-review | Each pushed head normally gets a new check ([example, 4 heads](https://github.com/better-lyrics/website/pull/5)); commits inside one push get none |
| PR too large | Check `skipped`, "did not run because this PR is too large". The limit is 200,000 characters ([docs](https://graphite.com/docs/ai-review-comments)) |
| Filtered out | Check `skipped`, "does not match your org's AI review filters" |
| Rate limit | Check `neutral`, "AI review skipped: hourly limit reached" ([example](https://github.com/EffortlessMetrics/perl-lsp-swarm/pull/19767)). The number is not published |
| Failure | Never seen; conclusion and wording **unknown** |
| Drafts | No documented rule. Most open drafts had no check; a few had one |
| Latency | All 71 checks in the first sample ran under 3 minutes. It usually started within 3 minutes of the commit time, sometimes 5 to 16. Vendor claims "seconds" ([feature page](https://graphite.com/features/ai-reviews)); no promised limit found |

Traps for a machine reader:

1. **Some heads get no check and no notice.** On several PRs the newest commit, a merge
   from the base branch, had none while earlier commits did
   ([PR 537](https://github.com/jfillman/clearance/pull/537),
   [PR 523](https://github.com/jfillman/clearance/pull/523), both merged).
   **Inference:** Graphite skips pushes that do not change the PR's diff. A waiter
   needs a timeout.
2. **The comment count is cumulative for the PR, not for the head.** On
   [better-lyrics/website #5](https://github.com/better-lyrics/website/pull/5) the
   checks on four successive heads read 1, 2, 2, 2, while only the first two heads got
   a review, with one comment each. "Left 2 comments" on a head does not mean 2 new
   findings on it.
3. **A head with only old findings has no review.** Match inline comments by
   `original_commit_id` (the reviewed commit); `commit_id` moves forward as GitHub
   re-anchors the comment.

**Usable signal:** `gh api repos/<repo>/commits/<sha>/check-runs`, filtered to app
`graphite-app` and name `Graphite / AI Reviews`, `status: completed`. Read the
conclusion, then the comments. In the timestamps checked, comments were posted before
the check completed.

## Does the team have to change how it works?

No for the review itself: "no changes required to your existing PR workflow", on
ordinary GitHub PRs ([setup](https://graphite.com/docs/ai-reviews-setup)). The stacking
CLI and merge queue are separate features. An organization owner must install the
GitHub App, and someone must enable the repository and set rules in Graphite's web app
(same page).

## Comparison

### Price and limits

| | Graphite | CodeRabbit |
|---|---|---|
| This repo (public, organization) | Starter $20 per user/month billed annually, "limited" AI reviews; Team $40, unlimited ([pricing](https://graphite.com/pricing)) | Free open-source access ([plans](https://docs.coderabbit.ai/management/plans)) |
| Free tier | Hobby: personal repositories only, limited reviews ([FAQ](https://graphite.com/docs/pricing-faq)) | Free plan: PR summaries only. Open-source access: full reviews, rate limited |
| Limits | Hourly per author (observed); numbers unpublished | Open source: 1 to 10 PR reviews per developer per hour by star count, 100 to 300 files; under 10 stars may need a manual trigger ([plans](https://docs.coderabbit.ai/management/plans)) |
| Paid, if needed | 30-day Team trial | Per review: Essentials $1 per 25 files, at most $5; Advanced $3 per 50, at most $10. Existing seats: $30, $60 or $90 per developer/month ([pricing](https://www.coderabbit.ai/pricing)) |

**Inference:** one human author means one Graphite seat, but Graphite counts anyone
"whose PR is reviewed by Graphite Agent" as a member
([FAQ](https://graphite.com/docs/pricing-faq)), so bot-authored PRs may add one.

### GitHub App permissions

From `GET /apps/{slug}`: [graphite-app](https://api.github.com/apps/graphite-app),
[coderabbitai](https://api.github.com/apps/coderabbitai).

| Permission | Graphite | CodeRabbit |
|---|---|---|
| `contents`, `pull_requests`, `checks`, `issues`, `workflows` | write | write |
| `actions` | **write** | read |
| `statuses` | read | **write** |
| Other | `administration`, `deployments`, member and organization data, `emails` read | `discussions`, `members`, `merge_queues` read |

Graphite's [security page](https://graphite.com/docs/privacy-and-security) lists
`issues` as read; the API says write. Neither app's access can be narrowed to
review-only.

### Data handling

| | Graphite | CodeRabbit |
|---|---|---|
| Training | Neither Graphite nor its AI subprocessors train on your data ([AI privacy](https://graphite.com/docs/ai-privacy-and-security)) | **Sources conflict**, see below |
| Retention | Code index is opt-in; deleted within 30 days of disabling ([indexing](https://graphite.com/docs/code-indexing-security)). Customer data deleted within 90 days of termination ([DPA](https://graphite.com/files/DPA.pdf), security annex) | Review caches up to 7 days, can be disabled; cache is not encrypted for open-source projects ([caching](https://docs.coderabbit.ai/reference/caching)). Learnings and embeddings kept until deletion is requested ([privacy](https://www.coderabbit.ai/privacy-policy)) |
| AI subprocessors | Docs: Anthropic and OpenAI. The DPA annex also lists Cohere, Gemini, Turbopuffer, Elastic, Modal and Vercel as "configurable" | OpenAI, Anthropic "or other" providers, with zero data retention ([terms 3.3](https://www.coderabbit.ai/legal/terms-of-service)) |
| Certifications | SOC 2 Type II ([security](https://graphite.com/docs/privacy-and-security)) | Not verified: the [trust center](https://trust.coderabbit.ai) did not render |

**The conflict.** CodeRabbit's terms and [FAQ](https://docs.coderabbit.ai/faq) say it
never trains on customer code. Its [privacy policy](https://www.coderabbit.ai/privacy-policy)
(updated 2026-10-16) says that promise "does not apply to open-source projects (OSS).
We use OSS to train our systems." This repo is public. **Inference:** assume CodeRabbit
may train on it. This applies today, whatever you decide about Graphite.

Graphite's [privacy policy](https://graphite.com/privacy) is dated July 2023 and its
[terms](https://graphite.com/terms-of-service) June 2025, both before the acquisitions.

### Configuration and access

| | Graphite | CodeRabbit |
|---|---|---|
| Custom rules | Web app prompts, or repo files by glob; Team plan and up ([customization](https://graphite.com/docs/ai-review-customization)) | `.coderabbit.yaml` path instructions or web app ([docs](https://docs.coderabbit.ai/configuration/path-instructions)) |
| AGENTS.md / CLAUDE.md | Only if added as a file rule (no automatic reading documented) | Read automatically ([guidelines](https://docs.coderabbit.ai/knowledge-base/code-guidelines)) |
| Path filters | `.gitattributes` `linguist-generated`; web app PR filters (author, path, label, title, base branch) | Path filters ([plans](https://docs.coderabbit.ai/management/plans)) and path instructions |
| Manual trigger | None documented; push a new commit | `@coderabbitai review`, `full review` ([commands](https://docs.coderabbit.ai/reference/review-commands)) |
| Every push / drafts | Not configurable in the docs read | Both configurable; drafts off by default; pauses after 5 reviewed pushes ([when reviews run](https://docs.coderabbit.ai/pr-reviews/when-reviews-run)) |
| Completion signal | Check run | `CodeRabbit` check run, or commit status ([status check](https://docs.coderabbit.ai/pr-reviews/status-check)) |
| API / CLI / MCP for results | None documented for review results; [GT MCP](https://graphite.com/docs/gt-mcp) is for stacking. Use GitHub's API | [REST API](https://docs.coderabbit.ai/api/index), [MCP](https://docs.coderabbit.ai/api/mcp/index), [CLI](https://docs.coderabbit.ai/cli/index); some need paid plans |

## Review quality

**Independent evidence:** Martian's open
[code-review-benchmark](https://github.com/withmartian/code-review-benchmark) offline
set. Method: 50 PRs from five large projects, 173 human-curated issues, an LLM judge
matching each tool comment to an issue. The figures below are my sums over all
categories from its `offline/results/<judge>/evaluations.json`.

| Judge model | Tool | Matched | Unmatched comments | Precision | Recall | F1 |
|---|---|---|---|---|---|---|
| claude-opus-5-5 | Graphite | 12 | 0 | 100% | 6.9% | 13.0% |
| claude-opus-5-5 | CodeRabbit | 107 | 259 | 29.2% | 61.8% | 39.7% |
| gpt-5.2 | Graphite | 11 | 4 | 73.3% | 6.4% | 11.7% |
| gpt-5.2 | CodeRabbit | 104 | 235 | 30.7% | 60.1% | 40.6% |

Limits: the Graphite comments were collected 2026-01-25/26 and CodeRabbit's between
January and April 2026, so both products may have changed. None of the five projects is
Python-only automation code like this one, or so small. The benchmark notes possible
training leakage. **Inference:** Graphite is quiet and usually right; CodeRabbit is
noisy and catches much more. Here a verifier filters the comments, so missed defects
cost more than noise.

**Vendor claims, not verified:** Graphite says under 5% of its comments get a negative
rating, and that teams using Graphite Chat catch more critical issues than with
competitors ([feature page](https://graphite.com/features/ai-reviews)).

For scale, CodeRabbit left about 145 inline comments (replies included) on this repo
from 2026-12-08 to 12-19 (observed).

## What switching would change

| File | Change |
|---|---|
| `docs/operations/orca.md:380,410-418` | Wait on the check run, not on a review with `commit_id` = head. New stop states: `success`, `skipped`, `neutral`, timeout. Collect unresolved `graphite-app[bot]` threads from all heads. Redo the latency figure |
| `docs/operations/coordinator-phases.md:108-115` | Same wait rule and names |
| `docs/operations/verifier-prompt.md:17,43-44,60,90` | Rename, including `{coderabbit_comments_or_none}` |
| `docs/policies/workflow.md:12,14` | Rename |
| `.claude/skills/cm-trust-review/SKILL.md:36` | Rename in the untrusted-data row |
| `scripts/bot_precheck.py:32,193` | Add `graphite-app` to `BOTS`. **Inference:** harmless without it, as Graphite posted only `COMMENTED` reviews |
| `tests/test_docs.py:101,105-113,139` | Asserts "CodeRabbit", "up to 20 minutes for CodeRabbit", "Review failed", "Review skipped" |
| `tests/test_bot_precheck.py:137`, `tests/test_coordinator_outputs.py:32` | Fixtures; optional |
| `docs/plans/*`, `docs/operations/runner-verification.md:102` | Historical records; leave. Add a new plan |
| Outside the repo | Install the app (organization owner), buy a seat, enable the repo, recreate rules |

There is no `.coderabbit.yaml` (confirmed locally and on GitHub). The CodeRabbit comment
markers in some docs are inert.

**Lost:** free reviews, the manual trigger, automatic reading of `AGENTS.md` and
`CLAUDE.md`, the walkthrough summary and risk rating, the review API and MCP server, and most of
the recall measured above.

### Ruleset and `d3hl-codex`

Observed ruleset "protect main": PR required, 0 approvals, required checks `unit (3.9)`,
`unit (3.13)` and `codex-verification` (pinned to app 5511451); bypass actors are that
app and one user.

- No conflict from the review itself. Its `COMMENTED` review is ignored by
  `contract_master/github.py:187`, and only a `User` can veto (`github.py:194`).
- **Inference:** Graphite is not a bypass actor, so it cannot merge without the three
  checks, and its `checks: write` cannot satisfy the pinned `codex-verification`.
- **Inference:** once checks pass, a merge through Graphite's web app or queue would
  work without `codex-merge`'s approval. A merge made as the bypass user would also
  inherit that bypass. Do not use Graphite's merge features, and never add its app to
  the bypass list. CodeRabbit's app also holds `contents: write`.
- Do not make `Graphite / AI Reviews` a required check: a head without one would block.

## Worth fixing whatever you decide

- `docs/operations/orca.md:412-413` ends the wait on a "Review skipped" notice in PR
  comments. The star-limit comment on #212 does **not** contain that text; the words
  appear in the `CodeRabbit` check run's title ("Review skipped: manual review required
  for this OSS repository"). **Inference:** a literal reader waits the full 20 minutes,
  and either way the verifier gets `none`.
- The same wait misses clean reviews. On #209 CodeRabbit finished with "No actionable
  comments" and posted **no** formal review, only its summary comment and a `CodeRabbit`
  check run on the head (`success`, title "Finished"), so there is no review whose
  `commit_id` equals the head (observed). **Inference:** waiting on the `CodeRabbit` check
  run for the exact head covers findings, clean reviews and skips with one rule.
- To get reviews back: post `@coderabbitai review` once per verification head (a new
  outward write for the coordinator, subject to the hourly limit), tick the box by
  hand, reach 10 stars, or pay per review.
- `chatgpt-codex-connector[bot]` already reviews PRs here automatically; no file read
  for this note feeds it to the verifier. It hit its usage limit on #210.

## Open unknowns

- Graphite's check on a failed review, and whether it ever shows `in_progress`.
- Its rule for drafts and for merge-from-base pushes.
- Starter's monthly review allowance, the hourly limit, and month-to-month prices.
- Whether Graphite offers an unadvertised open-source discount.
- Both trust centers ([Cursor](https://trust.cursor.com), which Graphite links to, and
  [CodeRabbit](https://trust.coderabbit.ai)) need a browser; certifications beyond
  Graphite's SOC 2 and both current subprocessor lists there are unread.
- Which privacy text binds CodeRabbit on training for public repositories.
- How #209 got its review.
- Current Graphite review quality; no independent evidence newer than January 2026
  found.
