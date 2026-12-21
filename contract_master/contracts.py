"""Small validator for the JSON Schema subset used by our portable v1 contracts."""
import functools
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]


class ContractError(ValueError):
    pass


class ProviderError(ContractError):
    """A provider call failed or returned incomplete data. Says nothing about the issue itself."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def safe_path(value):
    p = PurePosixPath(value)
    if not value or p.is_absolute() or ".." in p.parts or "\\" in value or ":" in value or value != p.as_posix():
        raise ContractError("Expected a normalized repository-relative path")
    return value


def within(path, scopes):
    safe_path(path)
    return any(path == s or path.startswith(s.rstrip("/") + "/") for s in scopes)


TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
# The JSON Schema subset _validate implements. Anything else in a schema is an
# error, so a new keyword can never be silently ignored.
KEYWORDS = {"$schema", "$id", "title", "type", "properties", "required", "additionalProperties", "items",
            "const", "enum", "minItems", "uniqueItems", "minLength", "pattern", "minimum", "oneOf"}


@functools.lru_cache(maxsize=None)
def schema(name):
    value = json.loads((ROOT / "contracts" / "v1" / (name + ".schema.json")).read_text())
    check_schema(value, name)
    return value


def check_schema(node, location="schema"):
    unknown = set(node) - KEYWORDS
    if unknown:
        raise ContractError(location + ": unsupported schema keyword " + ", ".join(sorted(unknown)))
    if "type" in node and node["type"] not in TYPES:
        raise ContractError(location + ": unsupported type " + str(node["type"]))
    if not isinstance(node.get("additionalProperties", False), bool):
        raise ContractError(location + ": additionalProperties must be true or false")
    pattern = node.get("pattern")
    if pattern is not None and not (pattern.startswith("^") and pattern.endswith("$")):
        # Standard validators search; ours full-matches. Anchors make both agree.
        raise ContractError(location + ": pattern must be anchored with ^ and $")
    for key, child in node.get("properties", {}).items():
        check_schema(child, location + "." + key)
    if "items" in node:
        check_schema(node["items"], location + "[]")
    if "oneOf" in node:
        variants = node["oneOf"]
        if not isinstance(variants, list) or not variants:
            raise ContractError(location + ": oneOf must be a non-empty array")
        for index, child in enumerate(variants):
            check_schema(child, location + ".oneOf[" + str(index) + "]")


def validate(name, value):
    _validate(schema(name), value, name)
    return value


def _validate(schema, value, location):
    if "oneOf" in schema:
        matches = 0
        for child in schema["oneOf"]:
            try:
                _validate(child, value, location)
            except ContractError:
                continue
            matches += 1
        if matches != 1:
            raise ContractError(location + ": does not match exactly one variant")
    kind = schema.get("type")
    if kind and (not isinstance(value, TYPES[kind]) or (kind == "integer" and isinstance(value, bool))):
        raise ContractError(location + ": invalid type")
    if "const" in schema and value != schema["const"]:
        raise ContractError(location + ": unsupported constant/version")
    if "enum" in schema and value not in schema["enum"]:
        raise ContractError(location + ": invalid enum")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                raise ContractError(location + ": missing " + key)
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False and set(value) - set(props):
            raise ContractError(location + ": unknown fields")
        for key, item in value.items():
            if key in props:
                _validate(props[key], item, location + "." + key)
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise ContractError(location + ": empty collection")
        if schema.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in value}) != len(value):
            raise ContractError(location + ": duplicate items")
        for i, item in enumerate(value):
            _validate(schema.get("items", {}), item, location + "[" + str(i) + "]")
    if isinstance(value, str):
        # Deliberately stricter than JSON Schema: whitespace-only text does not count.
        if len(value.strip()) < schema.get("minLength", 0):
            raise ContractError(location + ": empty string")
        if schema.get("pattern") and not re.fullmatch(schema["pattern"], value):
            raise ContractError(location + ": invalid format")
    if isinstance(value, int) and "minimum" in schema and value < schema["minimum"]:
        raise ContractError(location + ": below minimum")


LABEL_PREFIX = "repo:"
# Claude adds this to every issue it writes; a person removing it is the approval.
APPROVAL_LABEL = "needs-approval"
MANUAL_LABEL = "manual"
OPS_LABEL = "type:ops"

# An advisory finding that mentions one of these still blocks: the verifier or the
# coordinator may have under-rated a security, secret-handling, permission, file-mode
# or sandbox finding, and recording must never wave those through.
BLOCKING_WORDS = ("secret", "token", "credential", "password", "permission", "chmod", "0777",
                  "world-writable", "sandbox", "injection", "no_log")


def finding_text(finding):
    """A finding's text; a plain string stands for itself (it is always a correction)."""
    return finding if isinstance(finding, str) else finding["text"]


def finding_severity(finding):
    """A finding's severity; a legacy plain string counts as blocking."""
    return "blocking" if isinstance(finding, str) else finding["severity"]


def is_correction(finding):
    """True for anything that must cause rework: strings, blocking, or security advisories."""
    if finding_severity(finding) == "blocking":
        return True
    text = finding_text(finding).lower()
    return any(word in text for word in BLOCKING_WORDS)


def normalize_finding(finding):
    """The envelope form of a finding: an object whose severity the classifier cannot lower."""
    severity = "blocking" if is_correction(finding) else "advisory"
    return {"text": finding_text(finding), "severity": severity}


def route(registry, issue):
    """Check the issue's repository label against the block's repo_id.

    Labels never choose a repository on their own: a missing, unknown or conflicting
    label, or one that names another repository, needs clarification before dispatch.
    """
    labels = issue.get("repo_labels", [])
    owners = {p["linear_label"]: r for r, p in registry["repositories"].items() if p.get("linear_label")}
    expected = registry["repositories"][issue["repo_id"]].get("linear_label")
    if len(labels) > 1:
        raise ContractError("Conflicting repository labels: " + ", ".join(labels))
    if labels:
        label = labels[0]
        if label not in owners:
            raise ContractError("Repository label " + label + " is not registered")
        if owners[label] != issue["repo_id"]:
            raise ContractError("Repository label " + label + " routes to " + owners[label]
                                + ", but the automation block names " + issue["repo_id"])
    elif expected:
        raise ContractError("Missing repository label " + expected + " for " + issue["repo_id"])


def validate_registered_issue(registry, issue):
    """Verify an executable issue snapshot against registered repository scope and checks."""
    validate("issue", issue)
    repo = registry["repositories"].get(issue["repo_id"])
    if not repo or issue["project_id"] not in repo["linear_projects"]:
        return None
    route(registry, issue)
    if issue["base_commit"] == "0" * 40:
        raise ContractError("Placeholder base commit is not executable")
    for path in issue["allowed_scope"]:
        safe_path(path)
        if not within(path, repo["allowed_scope"]):
            raise ContractError("Issue cannot expand registered scope")
    if not set(issue["required_checks"]).issubset(repo["checks"]):
        raise ContractError("Issue cannot introduce commands")
    return repo
