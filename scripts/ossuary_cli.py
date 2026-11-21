#!/usr/bin/env python3
"""Drive the store, the validity engine and recall from a terminal, before any server, hook or manifest exists.

Each subcommand calls the function its MCP tool will call and prints that tool's JSON on stdout:

  record    trace_store.record_claim(..., checker=validity.checker_for(repo))  ->  {claim_id, state}
  validate  validity.check_claim(...)                                           ->  {state, drift[], checked_at}
  recall    recall.recall_claims(...)                                           ->  the recall envelope

The record and validate shapes follow dossier section 8; the MCP server spec does not exist yet, so they
are an assumption to confirm there. Errors print {"error", "message"} on stderr and exit 1.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import recall, trace_store, validity  # noqa: E402


def _anchor(spec: str, repo, head: str) -> trace_store.AnchorInput:
    kind, sep, value = spec.partition(":")
    if not sep or not value:
        raise trace_store.InvalidAnchor(f"anchor must be KIND:VALUE, got {spec!r}")
    if kind == "path_blob":
        return trace_store.AnchorInput("path_blob", path=value)
    if kind == "symbol_span":
        path, sep, symbol = value.partition("::")
        if not sep or not symbol:
            raise trace_store.InvalidAnchor(f"symbol_span must be symbol_span:PATH::SYMBOL, got {spec!r}")
        norm = trace_store.normalize_repo_path(trace_store.repo_root(repo), path)
        span = validity.compute_span_sha(repo, head, norm, symbol)
        if span is None:
            raise trace_store.AnchorNotFound(f"{symbol} cannot be located in {norm} at {head[:7]}")
        return trace_store.AnchorInput("symbol_span", path=norm, symbol=symbol, span_sha=span)
    if kind == "test_node":
        return trace_store.AnchorInput("test_node", test_node=value)
    if kind in ("config_key", "external"):
        return trace_store.AnchorInput(kind, value=value)
    raise trace_store.InvalidAnchor(f"unknown anchor kind {kind!r}")


def cmd_record(args, conn, repo, repo_id) -> dict:
    head = trace_store.resolve_head(repo)
    ci = trace_store.ClaimInput(repo_id=repo_id, subject=args.subject, predicate=args.predicate, object=args.object,
                                author_agent=args.author, anchors=tuple(_anchor(a, repo, head) for a in args.anchor),
                                scope_paths=tuple(args.scope), task_ref=args.task_ref, supersedes=args.supersedes)
    res = trace_store.record_claim(conn, repo, ci, checker=validity.checker_for(repo))
    return {"claim_id": res.claim_id, "state": res.state}


def cmd_validate(args, conn, repo, repo_id) -> dict:
    o = validity.check_claim(conn, repo, args.claim_id, rerun_tests=args.rerun_tests)
    docket = trace_store.get_docket(conn, args.claim_id)
    detail = o.result.detail if o.result is not None else (
        validity.CheckDetail.from_json(o.record.detail, o.record.outcome) if o.record and o.record.detail else None)
    drift = []
    for f in (detail.findings if detail else ()):
        if f.verdict is validity.Verdict.DRIFT:
            drift.append({"anchor_id": f.anchor_id, "kind": f.kind, "path": f.path, "symbol": f.symbol,
                          "recorded": f.recorded, "current": f.current,
                          "first_change": f.first_change.to_json() if f.first_change else None})
    return {"state": docket.state, "drift": drift, "checked_at": o.record.checked_at if o.record else None}


def cmd_recall(args, conn, repo, repo_id) -> dict:
    return recall.recall_claims(conn, repo, repo_id, args.query, scope_paths=args.scope or None, limit=args.limit)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ossuary_cli", description=__doc__.split("\n\n")[0])
    p.add_argument("--data-dir", type=Path, default=None,
                   help="app data directory (default: <app root>/data, resolved from this file)")
    p.add_argument("--repo", type=Path, default=None, help="repository (default: repoPath in <data-dir>/config.json)")
    p.add_argument("--repo-id", default=None, help="repository id stored on claims (default: the repository's real path)")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("record", help="record a claim and check it once at HEAD")
    r.add_argument("--subject", required=True)
    r.add_argument("--predicate", required=True)
    r.add_argument("--object", required=True)
    r.add_argument("--anchor", action="append", default=[], metavar="KIND:VALUE",
                   help="path_blob:PATH | symbol_span:PATH::SYMBOL | test_node:PATH::NAME | config_key:V | external:V")
    r.add_argument("--scope", action="append", default=[], metavar="PATH")
    r.add_argument("--author", default="cli")
    r.add_argument("--task-ref", default=None)
    r.add_argument("--supersedes", default=None, metavar="CLAIM_ID")
    r.set_defaults(func=cmd_record)

    v = sub.add_parser("validate", help="check one claim at HEAD and persist the check")
    v.add_argument("claim_id")
    v.add_argument("--rerun-tests", action="store_true", help="run each cited test once (deep check)")
    v.set_defaults(func=cmd_validate)

    q = sub.add_parser("recall", help="what the ledger knows, with states")
    q.add_argument("query")
    q.add_argument("--scope", action="append", default=[], metavar="PATH")
    q.add_argument("--limit", type=int, default=None)
    q.set_defaults(func=cmd_recall)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        data_dir = args.data_dir or trace_store.data_dir_for(__file__)
        repo = args.repo or trace_store.load_repo_path(data_dir)
        repo_id = args.repo_id or os.path.realpath(repo)
        conn = trace_store.open_store(data_dir)
        try:
            out = args.func(args, conn, str(repo), repo_id)
        finally:
            conn.close()
    except (trace_store.TraceStoreError, recall.RecallError, ValueError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=False, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
