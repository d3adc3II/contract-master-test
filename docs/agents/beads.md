# Beads

Beads (`bd`) tracks bugs in contract-master itself, and `bd remember` holds lessons for
agents working here. Linear owns requirements and all work in target repositories
([issue tracker](issue-tracker.md)).

The SessionStart hook runs `bd prime`, which loads the command reference. Run it again
after compaction or when Beads context is missing. Use `--json` in scripts.

File a bug with `bd create "<title>" -t bug -p <0-4> --description "<details>"`.

Beads writes commit to its own Dolt history; do not commit, push or run `bd dolt push`
unless the person asks.

Do not rerun `bd setup claude` or `bd setup codex` here: they write long generated blocks
into `AGENTS.md` and `CLAUDE.md`. Use `bd setup <recipe> --check` to inspect an
integration.
