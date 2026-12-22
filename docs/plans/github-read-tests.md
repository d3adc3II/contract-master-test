# Test every refusal of the GitHub reads (D3S-299)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes"). Tracked by
[D3S-299](https://linear.app/d3space/issue/D3S-299). Requested by the owner in chat on
2026-12-22, from a static-analyzer hotspot report. The code is outside
`governance_review.allowed_paths`, so a person merges.

## Why

`github.py` grew by one read for each new feature, and [D3S-289](github-reads.md) has already put
those reads in one module. Its structure needs no change; its protection had gaps:

1. **5 of 17 refusals had no test.** One is the check that `gh` succeeded. `gh api` prints GitHub's
   error as valid JSON, so without that check an error would be read as an answer.
2. **19 of 113 weakened conditions went unnoticed.** Four of the five check conclusions that stop a
   merge could be dropped, and the routine would then wait instead of stopping. "The newest run
   counts" was tested only with the newest run last.
3. **A leftover of D3S-289.** Three private helpers served only the `Reviews` class.

## Design

Behaviour does not change: same reads, results and refusal texts.

- `tests/test_github_reads.py` covers the refusals and conditions above.
- The page-cap tests stop a read that ignores the cap. Before, such a read filled the machine's memory
  instead of failing its test.
- `Reviews` holds the rules for approval and veto itself; the three helpers are gone.

## Rejected

- **Splitting the file by feature.** D3S-289 joined the reads so that paging and the meaning of a
  PR exist once.
- **One helper for "a full commit ID".** Three modules refuse anything else, each with its own error;
  joining them touches modules this change does not need.

## Not in this change

Replies with an unexpected shape that raise a raw Python error, and which App posted a required
check. Both change behaviour: [D3S-300](https://linear.app/d3space/issue/D3S-300).
