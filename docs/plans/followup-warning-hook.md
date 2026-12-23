# Follow-up warning hook (D3S-185)

Manual manager change (`docs/policies/skills.md`, "Manual manager changes").
Part of initiative I-4, [coordinator token reduction](coordinator-token-reduction.md).

## Why

Every request re-sends the whole conversation, so follow-ups in a finished coordinator
session are expensive. In run 833 (session `c1194f33`, 2026-12-09) the turn cost $0.83;
twelve prompts after `turn-end` added 91 requests and $6.24, 88% of the session. The
prompt already says follow-ups go to a new session or after `/clear`, but that rule
relies on memory.

## Goals, non-goals, anti-goals

- **Goal:** a prompt typed into a session whose turn has ended shows the person a
  warning (new session or `/clear`; `/compact` or `/effort low` for a small clean-up),
  and gives Claude one line so it can say the same.
- **Non-goal:** blocking prompts, ending sessions, running `/clear`, warning on context
  size alone, changing the PreToolUse guard.
- **Anti-goal:** a hook that ever blocks or breaks a prompt. Any error exits 0 silently.

## Approaches

| Option | Trade-off | Verdict |
|---|---|---|
| `UserPromptSubmit` hook reading the transcript for a successful `turn-end` | per-session, no state, reuses the cost parser | **chosen** |
| Hook reading the lease table | the table is global: it cannot tell which session ended its turn | rejected |
| Marker file written at `turn-end` | new state to clean up; a chat session would see another session's marker | rejected |

## Design

- `contract_master/transcripts.py` holds the transcript parsing shared with
  `scripts/coordinator_cost.py`: `events`, the strict `TURN_START`/`TURN_END` command
  patterns and `lease_events`, which yields each *successful* lease call in order. A
  `turn-start` succeeds when its result carries a lease ID; a `turn-end` succeeds when
  its result carries `"released": true`. A grep, a quoted command, text that names the
  command, a refused call or a `turn-end` with `"released": false` yields nothing.
- `turn_ended(path)` is true when the last successful lease event is a `turn-end`
  (owner, 2026-12-10: a new `turn-start` in the same session clears the warning).
  A chat session that never ran `turn-start` has no `turn-end` with a released lease
  of its own, so it is never warned.
- `contract_master/followup_hook.py` reads the hook input, checks `transcript_path`
  and prints `systemMessage` plus `hookSpecificOutput.additionalContext`. No
  `decision`, so the prompt goes ahead. Every prompt after `turn-end` warns again.
- Speed: only lines that name `contract_master` or a pending tool-use ID are parsed as
  JSON, so a 5 MB transcript is scanned in well under 200 ms.
- `coordinator_cost.py` imports the shared module; its turn split now uses the strict
  `TURN_END` command match (before: any command containing "turn-end"); the cost
  table for the recent sessions is unchanged.

## Steps (test first)

1. `tests/test_followup_hook.py`: warns after a successful `turn-end` and on each later
   prompt; silent with no `turn-end`, a refused or unreleased one, a grep or a quote,
   a chat session, a new `turn-start` after `turn-end`; exits 0 silently on bad JSON
   input and an unreadable transcript; a 5 MB transcript takes under 200 ms; the
   settings file registers the hook.
2. Move parsing into `contract_master/transcripts.py`; keep `test_coordinator_cost.py`
   passing.
3. Add the hook module and the `UserPromptSubmit` entry in `.claude/settings.json`.
4. Name the hook in `coordinator-prompt.md` (follow-up paragraph) and `orca.md`.
5. `python3 -m unittest discover -s tests -v`, then a PR (`cm-trust-review`: it adds a
   hook to the shared settings).
