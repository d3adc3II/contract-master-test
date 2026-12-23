"""PreToolUse guard for coordinator turns: Claude plans, DeepSeek implements,
Antigravity verifies (Codex as the quota fallback), the Codex App merges.

Loaded for every session by the shared `.claude/settings.json`, but it acts only while a
coordinator turn holds a live turn lease (`turn-start` .. `turn-end`); otherwise every call
passes, so person-led contract-master changes keep working. Orca refuses `--settings` in a
Claude automation's extra arguments, so the lease is how a hook knows a turn is running.
An unreadable manager database counts as no turn: `turn-start` would fail on it too.

Reads one Claude Code hook event on stdin. Exit 2 blocks the tool call and the stderr reason
goes back to Claude. During a turn it fails closed on input it cannot read, and on a call whose
check fails. It is a guard rail for an honest agent, not a sandbox: it checks plain commands,
also inside `if`, `for`, `{ }` and `bash -c`, but not in `eval`, backticks, a `"$( )"` in quotes,
shell functions, `sudo`, `xargs` or script files.
Linear writes in a turn go only through the manager outbox, so Linear write tools and
`orca linear` write commands are refused; of the GitHub MCP tools only reads pass.
"""
import json
import os
import re
import shlex
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / ".state/manager.sqlite3"
DATABASE_ENV = "CONTRACT_MASTER_GUARD_DATABASE"
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
AGENT_TOOLS = {"Agent", "Task"}
COMMAND_TOOLS = {"Bash", "Monitor"}
READ_ONLY_AGENTS = {"Explore", "Plan", "claude-code-guide", "web-fetch"}
OPERATORS = "();<>|&\n"  # the characters of shell operators; the lexer joins neighbours, as in `);`
# A `#` at the start of a word begins a comment. Quoted and escaped text is kept, with a `#` right after it.
# After `)` a `#` may continue a word, as in `$(date)#1`, so it stays: too much is checked, not too little.
COMMENT_RE = re.compile(r"""(?P<kept>'[^']*'|"(?:\\.|[^"\\])*"|\\\n|\\.\#*)|(?:^|(?<=[\s(;<>|&]))\#[^\n]*""", re.DOTALL)
GUARDED_WORDS = ("worker-start", "git", "gh ", "linear", "sqlite", "codex ", "agy ", "--agent", "--provider")
GIT_OPTIONS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
GH_OPTIONS_WITH_VALUE = {"-R", "--repo", "--hostname"}
LINEAR_MCP_MATCHER = "mcp__.*[Ll][Ii][Nn][Ee][Aa][Rr].*"
# Older Linear MCP servers name reads `get_issue`; current ones use the exact names below. Any
# other name is refused as a write, so a new read tool stays blocked until it is added here.
LINEAR_READ_PREFIXES = ("get_", "list_", "search_", "extract_")
LINEAR_READ_TOOLS = frozenset("""
AggregateInitiatives AggregateProjects CheckTriageResponsibility DescribeEntityTypes ExtractImages
GetCurrentUser GetProjectUpdateDraft GetPullRequestCheckLogs GetPullRequestDiff GetPullRequestFile
GetRiskAssessment ListAutomationRepositories ListAutomations ListCycles ListDocumentTemplates
ListDocuments ListEligibleTeamsForSkillSharing ListInboxNotifications ListInitiativeLabels
ListInitiativeUpdates ListInitiativeViews ListInitiativesInView ListIssueLabels ListIssueTemplates
ListIssueViews ListIssues ListProjectLabels ListProjectTemplates ListProjectUpdates ListProjectViews
ListProjects ListPullRequests ListReleaseNotes ListReleasePipelines ListReleases ListReviewCriteria
ListTeamMembers ListTeamResources ListTeams ListUserSkills ListUsers ListWorkspaceResources
QueryInitiativeActivity QueryIssueActivity QueryProjectActivity ReadFile ReadSkillGuide
RetrieveEntities SearchDocumentation SearchEntities ViewImage
""".split())
HELP_OPTIONS = {"--help", "-h"}
LINEAR_READ_COMMANDS = {"issue", "list-issues", "list", "search", "team", "project"} | HELP_OPTIONS
ORCA_VALUE_OPTIONS = {"--workspace", "--environment", "--pairing-code"}
GITHUB_MCP_MATCHER = "mcp__.*[Gg][Ii][Tt][Hh][Uu][Bb].*"
GITHUB_READ_PREFIXES = ("get_", "list_", "search_")
# By exact name, from the server's documentation on 2026-12-23: `mark_all_notifications_read` is a write.
GITHUB_READ_TOOLS = {"actions_get", "actions_list", "custom_properties_read", "issue_read", "projects_get",
                     "projects_list", "pull_request_read", "repository_ruleset_read"}
ORCA_ENV_RE = re.compile(r"^\$\{?ORCA(?:_CLI_COMMAND)?(?::-[^}]*)?\}?$")
WRAPPER_VALUE_OPTIONS = {
    "env": {"-u", "--unset", "-C", "--chdir", "--argv0"},
    "timeout": {"-k", "--kill-after", "-s", "--signal"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"},
    "stdbuf": {"-i", "--input", "-o", "--output", "-e", "--error"},
    "exec": {"-a"},
}
# `codex exec` (alias `e`) and `codex review` run a model non-interactively; other codex
# subcommands (login status, --version) stay allowed.
CODEX_RUN_SUBCOMMANDS = {"exec", "e", "review"}
RAW_VERIFIER = ("Blocked a raw verifier run: verify only through the wrappers, "
                "`python3 -m contract_master antigravity-verify CHECKOUT PROMPT SCHEMA OUTPUT`, and "
                "`codex-verify` with the same arguments when Antigravity defers. They fix the model, "
                "the sandbox and the structured output.")
# Words that open a shell block or condition; a command follows them directly.
SHELL_KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "{", "!", "time"}
WRAPPERS = set(WRAPPER_VALUE_OPTIONS) | {"command", "nohup", "setsid"} | SHELL_KEYWORDS
SHELLS = {"bash", "sh", "zsh", "dash"}
RAW_DATABASE = ("Blocked raw access to the manager database: it bypasses the manager's fenced transactions. "
                "Use the read-only commands `tasks`, `show TASK`, `outbox-list`, `review-list` or `review-show KEY`.")
LINEAR_WRITE = "Blocked a Linear write: coordinator turns write Linear only through the manager outbox (flush-one)."
GITHUB_WRITE = ("Blocked a GitHub MCP tool that is not a known read: the manager pushes and opens PRs, and only the "
                "Codex App merges, through codex-merge or review-merge.")
HANDOFF = ("Coordinator turns hand implementation and testing to DeepSeek through Orca, "
           "verification to Antigravity (antigravity-verify, or codex-verify when it defers) "
           "and merge to the Codex App; "
           "Claude does not do them itself.")


def allowed_runners(root=ROOT):
    """(environment, agent) pairs of the enabled DeepSeek runners the registry references."""
    paths = set()
    _collect_runner_configs(json.loads((root / "config/registry.json").read_text()), paths)
    pairs = set()
    for relative in sorted(paths):
        runner = json.loads((root / relative).read_text())
        if runner.get("enabled") is True and runner.get("role") == "deepseek" \
                and runner.get("environment") and runner.get("agent"):
            pairs.add((runner["environment"], runner["agent"]))
    return pairs


def _collect_runner_configs(node, paths):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "runner_config" and isinstance(value, str):
                paths.add(value)
            else:
                _collect_runner_configs(value, paths)
    elif isinstance(node, list):
        for value in node:
            _collect_runner_configs(value, paths)


def turn_active(database=None, clock=time.time):
    """True while a coordinator turn holds an unexpired lease in the manager database."""
    path = Path(database or os.environ.get(DATABASE_ENV) or DATABASE)
    if not path.is_file():
        return False
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            row = connection.execute("SELECT expires FROM turn_lease WHERE id=1").fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return False
    return bool(row) and row[0] > clock()


def check(event, root=ROOT):
    """Return the reason to block this tool call during a turn, or None to let it run."""
    tool = event.get("tool_name")
    tool_input = event.get("tool_input") or {}
    if tool in AGENT_TOOLS:
        return _check_agent(tool_input.get("subagent_type") or "general-purpose")
    if (tool or "").startswith("mcp__"):
        return _check_mcp(tool)
    if tool == "Workflow":
        return "Blocked a Workflow: its script can start subagents that are not read-only. " + HANDOFF
    if tool in EDIT_TOOLS:
        return _check_edit(tool_input.get("file_path") or tool_input.get("notebook_path"), event.get("cwd"))
    if tool in COMMAND_TOOLS:
        return _check_command(tool_input.get("command") or "", root)
    return None


def _check_agent(kind):
    if kind in READ_ONLY_AGENTS:
        return None
    return ("Blocked a " + kind + " subagent: only read-only subagents (" + ", ".join(sorted(READ_ONLY_AGENTS))
            + ") run in a coordinator turn. " + HANDOFF)


def _check_mcp(tool):
    """Only known reads of a Linear or GitHub MCP server pass; tools of other servers are not checked."""
    name = tool.rsplit("__", 1)[-1]
    if "linear" in tool.lower():
        return None if name in LINEAR_READ_TOOLS or name.startswith(LINEAR_READ_PREFIXES) else LINEAR_WRITE
    if "github" in tool.lower():
        return None if name in GITHUB_READ_TOOLS or name.startswith(GITHUB_READ_PREFIXES) else GITHUB_WRITE
    return None


def _check_edit(path, cwd):
    if not path:
        return "Blocked an edit without a file path. " + HANDOFF
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = Path(cwd or ".") / target
    target = target.resolve()
    roots = {Path(tempfile.gettempdir()).resolve()}
    if Path("/tmp").is_dir():
        roots.add(Path("/tmp").resolve())
    for allowed in roots:
        try:
            target.relative_to(allowed)
            return None
        except ValueError:
            continue
    return ("Blocked edit of " + str(target) + ". " + HANDOFF + " Write spec, body and report files under "
            + str(sorted(roots)[0]) + " instead.")


def segments(command):
    """Split a shell command into simple commands (lists of words). Raises ValueError if unparsable."""
    # Lex the whole command so quote state carries across lines; an unquoted newline ends a command.
    # shlex would drop a comment together with its newline, and start one inside a word such as `a#b`.
    command = COMMENT_RE.sub(lambda match: match.group("kept") or "", command)
    lexer = shlex.shlex(command.replace("\\\n", " "), posix=True, punctuation_chars=OPERATORS)
    lexer.commenters = ""
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    result, current = [], []
    for token in lexer:
        if _ends_command(token):
            if current:
                result.append(current)
            current = []
        else:
            current.append(token)
    if current:
        result.append(current)
    return result


def _ends_command(token):
    """True for an operator between commands; a redirection such as `>&` stays inside its command."""
    characters = set(token)
    if not token or not characters <= set(OPERATORS):
        return False
    return not characters & set("<>") or bool(characters & set("();\n"))


def _check_command(command, root):
    try:
        parts = segments(command)
    except ValueError:
        if any(word in command for word in GUARDED_WORDS):
            return "Blocked a command the coordinator guard cannot parse. Rewrite it as plain commands."
        return None
    for words in parts:
        reason = _check_words(words, root)
        if reason:
            return reason
    return None


def _check_words(words, root):
    words = _unwrap(words)
    if not words:
        return None
    program, rest = Path(words[0]).name, words[1:]
    if _touches_database(words, program):
        return RAW_DATABASE
    return (_check_raw_verifier(program, rest)
            or _check_git(program, rest)
            or _check_shell(program, rest, root)
            or _check_gh(program, rest)
            or _check_orca_linear(words)
            or _check_claude_handoff(words)
            or _check_worker_start(words, root))


def _check_raw_verifier(program, rest):
    raw = program == "agy" or (program == "codex" and CODEX_RUN_SUBCOMMANDS & set(rest))
    return RAW_VERIFIER if raw else None


def _check_git(program, rest):
    after = _skip_options(rest, GIT_OPTIONS_WITH_VALUE) if program == "git" else []
    if after and after[0] in ("commit", "push"):
        return "Blocked git " + after[0] + ". " + HANDOFF
    return None


def _check_shell(program, rest, root):
    return _check_command(_shell_script(rest), root) if program in SHELLS else None


def _check_gh(program, rest):
    after = _skip_options(rest, GH_OPTIONS_WITH_VALUE) if program == "gh" else []
    if after[:1] == ["pr"] and _skip_options(after[1:], GH_OPTIONS_WITH_VALUE)[:1] == ["merge"]:
        return "Blocked gh pr merge: only the Codex App merges, through codex-merge or review-merge."
    return None


def _check_orca_linear(words):
    # Global options may precede the group, so find it; an unknown word after it fails closed.
    if not _is_orca(words[0]) or "linear" not in words[1:]:
        return None
    after = _skip_options(words[words.index("linear", 1) + 1:], ORCA_VALUE_OPTIONS, HELP_OPTIONS)
    return LINEAR_WRITE if after and after[0] not in LINEAR_READ_COMMANDS else None


def _check_claude_handoff(words):
    for name in ("--agent", "--provider"):
        value = _flag(words, name)
        if value and value.lower().startswith("claude"):
            return "Blocked " + name + " " + value + ": Claude does not hand work to Claude. " + HANDOFF
    return None


def _touches_database(words, program):
    """sqlite3 itself, or any other program naming the manager database; the manager CLI may name it."""
    if program == "sqlite3":
        return True
    if not any("manager.sqlite3" in word for word in words):
        return False
    manager_cli = program and program.startswith("python") and "-m" in words \
        and words[words.index("-m") + 1:words.index("-m") + 2] == ["contract_master"]
    return not manager_cli


def _is_env_assignment(word):
    return "=" in word and not word.startswith(("-", "/", ".")) and word.split("=", 1)[0].isidentifier()


def _is_orca(word):
    return bool(word) and (Path(word).name.startswith("orca") or bool(ORCA_ENV_RE.fullmatch(word)))


def _skip_options(words, with_value, stop=()):
    """The words from the first one that is no option, or that is in `stop`; `with_value` options take a second word."""
    index = 0
    while index < len(words) and words[index].startswith("-") and words[index] not in stop:
        index += 2 if words[index] in with_value else 1
    return words[index:]


def _shell_script(words):
    """The script that `bash -c SCRIPT` runs, or an empty one."""
    for index, word in enumerate(words):
        if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", word):
            return "".join(_skip_options(words[index + 1:], {"-o", "-O"})[:1])
    return ""


def _unwrap(words):
    """The simple command without its environment assignments, wrappers (`env`, `timeout`) and shell keywords."""
    rest = list(words)
    while rest:
        while rest and _is_env_assignment(rest[0]):
            rest.pop(0)
        if not rest:
            return []
        name = Path(rest[0]).name
        if name not in WRAPPERS:
            return rest
        rest = _strip_wrapper(name, rest[1:])
    return []


def _strip_wrapper(name, args):
    value_opts = WRAPPER_VALUE_OPTIONS.get(name, set())
    index = 0
    while index < len(args):
        arg = args[index]
        if name == "command" and arg in ("-v", "-V"):
            return []
        if arg == "--":
            index += 1 + (name == "timeout")  # the duration
            break
        if name == "env" and _is_env_assignment(arg):
            index += 1
            continue
        if name == "env" and arg in ("-S", "--split-string") and index + 1 < len(args):
            return shlex.split(args[index + 1]) + args[index + 2:]
        if arg in value_opts:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        if name == "timeout":
            index += 1  # skip timeout duration positional argument
        break
    return args[index:]


def _is_worker_start(words):
    """True for an Orca `orchestration worker-start` launch, not a search term or echoed text."""
    if _is_orca(words[0]):
        after = _skip_options(words[1:], ORCA_VALUE_OPTIONS)
        if after[:1] == ["orchestration"] and "worker-start" in after:  # its options may come first
            return True
    return any(first == "orchestration" and second == "worker-start" for first, second in zip(words, words[1:]))


def _check_worker_start(words, root):
    if not _is_worker_start(words):
        return None
    try:
        runners = allowed_runners(root)
    except (OSError, ValueError) as error:
        return "Blocked worker-start: cannot read the runner registry (" + str(error) + ")."
    pair = (_flag(words, "--on"), _flag(words, "--agent"))
    if pair in runners:
        return None
    wanted = ", ".join("--on " + env + " --agent " + agent for env, agent in sorted(runners)) or "none enabled"
    return ("Blocked worker-start with --on " + str(pair[0]) + " --agent " + str(pair[1])
            + ": implementation workers must be a registered DeepSeek runner (" + wanted + "). "
            + "The start never reached Orca, so no Dispatch exists; fix the flags and run it once.")


def _flag(words, name):
    for index, word in enumerate(words):
        if word == name and index + 1 < len(words):
            return words[index + 1]
        if word.startswith(name + "="):
            return word[len(name) + 1:]
    return None


def main(stdin=None, stderr=None, database=None):
    stdin, stderr = stdin or sys.stdin, stderr or sys.stderr
    raw = stdin.read()
    if not turn_active(database):
        return 0
    try:
        event = json.loads(raw)
    except ValueError:
        print("Blocked: the coordinator guard could not read the hook event.", file=stderr)
        return 2
    try:
        reason = check(event) if isinstance(event, dict) else "Blocked: the hook event is not an object."
    except Exception as error:  # any other exit code than 2 would let the call run
        reason = "Blocked: the coordinator guard could not check this call (" + repr(error)[:200] + "). Simplify it."
    if reason:
        print(reason, file=stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
