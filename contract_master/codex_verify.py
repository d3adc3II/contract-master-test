"""Run Codex (`codex exec`) as the fallback verifier with fixed, read-only flags.

The coordinator calls this only after `antigravity-verify` returned `deferred` in the same
turn. It runs one fixed argv in a read-only sandbox, defers on a Codex quota error, checks
the result against the real contract with author `codex`, and writes only that verdict. It
never records anything in the manager: the coordinator passes the written verdict to
`verify` or `review-verify`.
"""
import json
import re
import subprocess
import tempfile
from pathlib import Path

from . import contracts
from .antigravity import check_checkout
from .contracts import ContractError

MODEL = "gpt-6-luna"
EFFORT = "high"
TIMEOUT = 2400
AUTHOR = "codex"
CONTRACTS = ("verification-result", "governance-verification")
# Codex quota and rate-limit texts (codex-rs/protocol/src/error.rs): "You've hit your usage
# limit", "Quota exceeded", "exceeded retry limit, last status: 429". Unknown errors raise.
QUOTA = re.compile(r"usage limit|quota exceeded|rate limit|\b429\b", re.IGNORECASE)
# Structure (type, properties, required, items, enum, const) is what strict structured output
# needs; value constraints stay with the local contract check, which always runs.
STRICT_KEYWORDS = {"type", "properties", "required", "additionalProperties", "items", "enum", "const",
                   "description"}


def contract_name(schema):
    name = Path(schema).name
    for contract in CONTRACTS:
        if name == contract + ".schema.json":
            return contract
    raise ContractError("codex-verify takes a verification contract schema (" + ", ".join(CONTRACTS)
                        + "), not " + name)


def strict_schema(node):
    """The contract without value constraints, for Codex's strict structured output.

    OpenAI strict mode supports `anyOf`, not `oneOf`, so a oneOf branch list is sent as
    anyOf; the local contract check still enforces exactly-one after Codex returns.
    """
    strict = {key: value for key, value in node.items() if key in STRICT_KEYWORDS}
    if "properties" in strict:
        strict["properties"] = {key: strict_schema(child) for key, child in strict["properties"].items()}
    if "items" in strict:
        strict["items"] = strict_schema(strict["items"])
    if "oneOf" in node:
        strict["anyOf"] = [strict_schema(child) for child in node["oneOf"]]
    return strict


def run(checkout, prompt_file, schema, output, runner=subprocess.run):
    name = contract_name(schema)
    check_checkout(runner, checkout)
    sent = strict_schema(contracts.schema(name))
    sent["properties"]["author"] = {"type": "string", "enum": [AUTHOR]}
    with tempfile.TemporaryDirectory(prefix="codex-verify-") as work:
        schema_file, message_file = Path(work) / "schema.json", Path(work) / "verdict.json"
        schema_file.write_text(json.dumps(sent))
        argv = ["codex", "exec", "--sandbox", "read-only", "--ephemeral", "--model", MODEL,
                "-c", "model_reasoning_effort=" + EFFORT, "--output-schema", str(schema_file),
                "--output-last-message", str(message_file), "--cd", str(checkout),
                Path(prompt_file).read_text()]
        try:
            completed = runner(argv, cwd=checkout, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ContractError("Codex did not finish within " + str(TIMEOUT) + " seconds") from None
        error = ((completed.stderr or "") + "\n" + (completed.stdout or "")).strip()
        if completed.returncode != 0:
            if QUOTA.search(error):
                return {"outcome": "deferred", "reason": "Codex quota: " + error[-200:]}
            raise ContractError("Codex failed (exit " + str(completed.returncode) + "): " + error[-200:])
        try:
            verdict = json.loads(message_file.read_text())
        except (OSError, ValueError):
            raise ContractError("Codex returned no JSON verdict") from None
    if not isinstance(verdict, dict) or verdict.get("author") != AUTHOR:
        raise ContractError("Codex verdict must be an object with author " + AUTHOR)
    contracts.validate(name, verdict)
    Path(output).write_text(json.dumps(verdict, indent=2) + "\n")
    return {"outcome": "verdict", "verdict": verdict["verdict"], "output": str(output)}
