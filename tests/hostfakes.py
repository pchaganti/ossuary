"""A fake app context, request and response for the in-gateway routes. No host is imported or started."""
import asyncio
import json
import os
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

from backend import routes, trace_store, validity
from backend.trace_store import AnchorInput as A, ClaimInput


@dataclass
class Reply:
    status: int
    body: dict


def respond(body, status=200):
    json.dumps(body)  # every answer must be JSON-serialisable, error paths included
    return Reply(status, body)


class Query(dict):
    def __init__(self, pairs=()):
        super().__init__()
        self.pairs = list(pairs)
        for k, v in self.pairs:
            self.setdefault(k, v)

    def getall(self, key, default=()):
        got = [v for k, v in self.pairs if k == key]
        return got if got else list(default)


class Request:
    def __init__(self, body=None, query=(), match=None, raw=None):
        self._body, self._raw = body, raw
        self.query = Query(query)
        self.match_info = dict(match or {})

    async def json(self):
        if self._raw is not None:
            return json.loads(self._raw)
        if self._body is None:
            raise ValueError("no body")
        return self._body


class Audit:
    def __init__(self, log, fail=False):
        self.log, self.fail, self.rows = log, fail, []

    def record(self, operation, outcome, *, resources="", error=""):
        self.log.append(("audit", operation, outcome))
        if self.fail:
            raise RuntimeError("audit store unavailable")
        self.rows.append((operation, outcome, resources, error))


class Job:
    def __init__(self):
        self.started, self.registered = [], []

    def register(self, kind, fn, *, cancellable=False, retention=0):
        self.registered.append((kind, fn, retention))

    def start(self, kind, *, dedupe_key="", params=None):
        self.started.append((kind, dedupe_key, dict(params or {})))
        return "run-0001"


class Cron:
    def __init__(self, jobs=(), result=True, raises=None):
        self.jobs, self.result, self.raises, self.ran = list(jobs), result, raises, []

    def list_jobs(self):
        return self.jobs

    async def run_job_async(self, job_id):
        self.ran.append(job_id)
        if self.raises:
            raise self.raises
        return self.result


def make_ctx(data_dir, *, job=None, cron=None, origin="http://127.0.0.1:5476", token="tok", audit_fails=False):
    log = []

    async def app_token():
        return token

    ctx = SimpleNamespace(data_dir=Path(data_dir) if data_dir else None, job=job, cron=cron, log=log,
                          audit=Audit(log, audit_fails), gateway_origin=lambda: origin, app_token=app_token)
    return ctx


def handlers(ctx):
    table = routes.register_routes(ctx, respond=respond)
    return {(r.method, r.path): r.handler for r in table}


def call(ctx, method, path, request=None):
    h = handlers(ctx)[(method, path)]
    return asyncio.run(h(request or Request(), ctx))


def world(tmp_path, repo):
    """A data dir whose config.json points at `repo`, with the store created."""
    data = Path(tmp_path) / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "config.json").write_text(json.dumps({"repoPath": str(repo.path)}))
    trace_store.open_store(data).close()
    return data


def record(data, repo, subject, obj, anchors, supersedes=None):
    conn = trace_store.open_store(data)
    try:
        repo_id = os.path.realpath(str(repo.path))   # the same id the routes and the hook read for this tree
        return trace_store.record_claim(conn, repo.path, ClaimInput(repo_id, subject, "uses", obj, "test",
                                                                    anchors=tuple(anchors), supersedes=supersedes),
                                        checker=validity.checker_for(repo.path)).claim_id
    finally:
        conn.close()


def blob(path):
    return A("path_blob", path=path)


class LessonServer:
    """A stand-in for the host's POST /api/lessons that records bodies and can refuse."""

    def __init__(self):
        self.bodies, self.queries, self.refuse = [], [], None
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                outer.queries.append(self.path)
                outer.bodies.append(json.loads(self.rfile.read(n)))
                if outer.refuse:
                    status, payload = outer.refuse
                else:
                    status, payload = 200, {"ok": True, "outcome": "added"}
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
