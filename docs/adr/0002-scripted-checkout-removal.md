# A scheduled script may delete finished task checkouts without asking

Bots only report, but finished task checkouts pile up faster than a person clears them,
so a plain script on a timer deletes them without asking. It deletes only a checkout that
the manager's record shows as finished, that holds nothing GitHub lacks, and that has been
left alone for a week; anything it cannot check is kept. Workspaces are never deleted by it.

## Considered options

- **An LLM bot that decides**: rejected, because a deletion cannot be undone and its rules
  could not be tested.
- **A bot that lists candidates for a person to pick** (what we had): safe, but the
  checkouts were not cleared.
