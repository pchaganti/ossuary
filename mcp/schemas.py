"""The five tool schemas and the argument validation. Standard library only.

Every rejection is an `ArgError` holding one sentence the caller can act on. Nothing here touches the store, git
or the engine; `mcp/tools.py` calls `validate` first and never lets a malformed value reach them.
"""
from __future__ import annotations

TOOL_NAMES = ("record_claim", "recall_claims", "validate_claim", "supersede_claim", "get_obligations")
ANCHOR_KINDS = ("path_blob", "symbol_span", "test_node", "config_key", "external")
# The fields each anchor kind takes. These are the names of trace_store.AnchorInput; nothing is invented.
ANCHOR_FIELDS = {
    "path_blob": ("path",),
    "symbol_span": ("path", "symbol"),
    "test_node": ("test_node",),
    "config_key": ("value",),
    "external": ("value",),
}
MAX_TEXT = 2000
MAX_ANCHORS = 16
MAX_SCOPE_PATHS = 20  # the same bound recall enforces; checked here so the sentence names the tool


class ArgError(ValueError):
    """A malformed argument. The message is the whole answer: what was wrong and what to send."""


_STRING = {"type": "string", "minLength": 1, "maxLength": MAX_TEXT}
_SCOPE = {"type": "array", "items": _STRING, "maxItems": MAX_SCOPE_PATHS,
          "description": "Repository-relative paths. A directory matches the files below it."}
_REPO = {**_STRING, "description": ("Absolute path of the repository this call is about. Defaults to the tree "
                                  "the claim or an absolute anchor path names, then to repoPath.")}
_ANCHOR = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(ANCHOR_KINDS)},
        "path": {**_STRING, "description": "Repository-relative file path (path_blob, symbol_span)."},
        "symbol": {**_STRING, "description": "Function or class name (symbol_span)."},
        "test_node": {**_STRING, "description": "<path>::<name> of a pytest node (test_node)."},
        "value": {**_STRING, "description": "The key or reference (config_key, external). Never resolves in v1."},
    },
    "required": ["kind"],
    "additionalProperties": False,
}

TOOLS = [
    {
        "name": "record_claim",
        "description": ("Record one belief about this repository as a triple, with at least one anchor, and check it "
                        "once at HEAD. Returns the claim_id and the state the check produced. To correct a wrong "
                        "belief, pass supersedes with the old claim_id, then call supersede_claim."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": _STRING, "predicate": _STRING, "object": _STRING, "repo": _REPO,
                "anchors": {"type": "array", "items": _ANCHOR, "minItems": 1, "maxItems": MAX_ANCHORS},
                "supersedes": {**_STRING, "description": "claim_id of the belief this one replaces."},
            },
            "required": ["subject", "predicate", "object", "anchors"],
            "additionalProperties": False,
        },
    },
    {
        "name": "recall_claims",
        "description": ("Look up recorded beliefs by query. Only VALID claims are returned in current, with their "
                        "text. Every other claim is returned in history or contradictions with its state, and is "
                        "not current. A recall that serves a VALID claim for a path also lets that path be edited."),
        "inputSchema": {
            "type": "object",
            "properties": {"query": _STRING, "scope_paths": _SCOPE, "repo": _REPO,
                           "limit": {"type": "integer", "minimum": 1}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "validate_claim",
        "description": ("Check one claim against the code at HEAD and store the check. Returns the state, the drift "
                        "found, and when the check was made. With rerun_tests true, each cited test runs once."),
        "inputSchema": {
            "type": "object",
            "properties": {"claim_id": _STRING, "rerun_tests": {"type": "boolean"}, "repo": _REPO},
            "required": ["claim_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "supersede_claim",
        "description": ("Confirm that new_claim_id replaces old_claim_id. The link is set when the new claim is "
                        "recorded with supersedes; this call checks it and brings the old claim's state in line. "
                        "It never creates the link."),
        "inputSchema": {
            "type": "object",
            "properties": {"old_claim_id": _STRING, "new_claim_id": _STRING},
            "required": ["old_claim_id", "new_claim_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_obligations",
        "description": ("List what must be settled before a task is done: one entry per claim whose state is not "
                        "VALID, excluding QUARANTINED and SUPERSEDED. Read-only; it runs no check."),
        "inputSchema": {
            "type": "object",
            "properties": {"scope_paths": _SCOPE, "repo": _REPO},
            "additionalProperties": False,
        },
    },
]


# ---------------------------------------------------------------- validation
def _text(tool: str, name: str, value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArgError(f"{tool}: {name} must be a non-empty string.")
    if len(value) > MAX_TEXT:
        raise ArgError(f"{tool}: {name} is {len(value)} characters; the limit is {MAX_TEXT}.")
    return value.strip()


def _scope(tool: str, value):
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_SCOPE_PATHS:
        raise ArgError(f"{tool}: scope_paths must be a list of at most {MAX_SCOPE_PATHS} paths.")
    return [_text(tool, "scope_paths entry", v) for v in value]


def _optional_text(tool: str, name: str, value):
    return None if value is None else _text(tool, name, value)


def _only(tool: str, args: dict, allowed: tuple) -> None:
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ArgError(f"{tool}: unknown argument {extra[0]!r}; it takes {', '.join(allowed)}.")


def _anchor(i: int, raw) -> dict:
    where = f"record_claim: anchors[{i}]"
    if not isinstance(raw, dict):
        raise ArgError(f"{where} must be an object with a kind.")
    kind = raw.get("kind")
    if kind not in ANCHOR_KINDS:
        raise ArgError(f"{where} has kind {kind!r}; use one of {', '.join(ANCHOR_KINDS)}.")
    need = ANCHOR_FIELDS[kind]
    extra = sorted(set(raw) - {"kind", *need})
    if extra:
        raise ArgError(f"{where} is a {kind} anchor and takes only {', '.join(need)}, not {extra[0]!r}.")
    out = {"kind": kind}
    for name in need:
        if name not in raw:
            raise ArgError(f"{where} is a {kind} anchor and needs {name}.")
        out[name] = _text("record_claim", f"anchors[{i}].{name}", raw[name])
    return out


def _validate_record_claim(args: dict) -> dict:
    allowed = ("subject", "predicate", "object", "anchors", "supersedes", "repo")
    _only("record_claim", args, allowed)
    out = {n: _text("record_claim", n, args.get(n)) for n in ("subject", "predicate", "object")}
    out["repo"] = _optional_text("record_claim", "repo", args.get("repo"))
    anchors = args.get("anchors")
    if not isinstance(anchors, list) or not anchors:
        raise ArgError("record_claim: anchors must be a list with at least one anchor; "
                       "a claim with none is quarantined at write.")
    if len(anchors) > MAX_ANCHORS:
        raise ArgError(f"record_claim: at most {MAX_ANCHORS} anchors; split the claim.")
    out["anchors"] = [_anchor(i, a) for i, a in enumerate(anchors)]
    sup = args.get("supersedes")
    out["supersedes"] = None if sup is None else _text("record_claim", "supersedes", sup)
    return out


def _validate_recall_claims(args: dict) -> dict:
    _only("recall_claims", args, ("query", "scope_paths", "limit", "repo"))
    limit = args.get("limit")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)):
        raise ArgError("recall_claims: limit must be an integer.")
    return {"query": _text("recall_claims", "query", args.get("query")),
            "scope_paths": _scope("recall_claims", args.get("scope_paths")), "limit": limit,
            "repo": _optional_text("recall_claims", "repo", args.get("repo"))}


def _validate_validate_claim(args: dict) -> dict:
    _only("validate_claim", args, ("claim_id", "rerun_tests", "repo"))
    rerun = args.get("rerun_tests", False)
    if not isinstance(rerun, bool):
        raise ArgError("validate_claim: rerun_tests must be true or false.")
    return {"claim_id": _text("validate_claim", "claim_id", args.get("claim_id")), "rerun_tests": rerun,
            "repo": _optional_text("validate_claim", "repo", args.get("repo"))}


def _validate_supersede_claim(args: dict) -> dict:
    _only("supersede_claim", args, ("old_claim_id", "new_claim_id"))
    return {n: _text("supersede_claim", n, args.get(n)) for n in ("old_claim_id", "new_claim_id")}


def _validate_get_obligations(args: dict) -> dict:
    _only("get_obligations", args, ("scope_paths", "repo"))
    return {"scope_paths": _scope("get_obligations", args.get("scope_paths")),
            "repo": _optional_text("get_obligations", "repo", args.get("repo"))}


_VALIDATORS = {
    "record_claim": _validate_record_claim,
    "recall_claims": _validate_recall_claims,
    "validate_claim": _validate_validate_claim,
    "supersede_claim": _validate_supersede_claim,
    "get_obligations": _validate_get_obligations,
}


def validate(name: str, arguments) -> dict:
    """The normalised arguments of one tool call, or an `ArgError`. `name` must be one of TOOL_NAMES."""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ArgError(f"{name}: arguments must be an object.")
    return _VALIDATORS[name](arguments)
