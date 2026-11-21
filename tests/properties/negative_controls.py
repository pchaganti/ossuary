"""Two deliberately broken stubs. Test code only: nothing under backend/ imports this module, and it is installed only
by `pytest --negative-control <name>` through tests/properties/conftest.py, which monkeypatches for one test.

validate-valid  `validity.validate` answers VALID for every claim. Property 7 (fail-closed) calls `validate` and
                must fail. Property 1 also calls it and passes, because a claim that never downgrades satisfies
                scope isolation. The other properties check through `check_claim`, `recall_claims` or the projection,
                which do not call `validate`, so they are unaffected.
recall-flat     `recall.recall_claims` moves every served claim into `current` with its true state and its text as
                `claim_text`. Property 6 (envelope contract) must fail. Properties 2 and 8 also read recall and pass,
                because the stub keeps the true state: a SUPERSEDED or CONTRADICTED claim is never shown as VALID.
                Those two properties are about the state served; property 6 is about the shape of the envelope.

One stub cannot do both: if every state were VALID, the envelope would have nothing to withhold and property 6 would
pass.
"""
from backend import recall, validity


def _validate_always_valid(real):
    def validate(conn, repo, claim_id, rerun_tests=False, **kw):
        result = real(conn, repo, claim_id, rerun_tests, **kw)
        return validity.ValidationResult(validity.Outcome.VALID, result.detail)
    return validate


def _recall_flat(real):
    def recall_claims(conn, repo, repo_id, query, scope_paths=None, limit=None, **kw):
        env = real(conn, repo, repo_id, query, scope_paths=scope_paths, limit=limit, **kw)
        served = list(env["history"]) + [m for g in env["contradictions"] for m in g["claims"]]
        flat = [{"claim_id": h["claim_id"], "claim_text": h["recorded_text"], "state": h["state"], "reason": h["reason"],
                 "evidence_summary": h["evidence_summary"], "as_of": h["as_of"]} for h in served]
        return {**env, "current": list(env["current"]) + flat, "history": [], "contradictions": []}
    return recall_claims


def install(which: str, monkeypatch) -> None:
    if which == "validate-valid":
        monkeypatch.setattr(validity, "validate", _validate_always_valid(validity.validate))
    elif which == "recall-flat":
        monkeypatch.setattr(recall, "recall_claims", _recall_flat(recall.recall_claims))
    else:
        raise ValueError(f"unknown negative control {which!r}")
