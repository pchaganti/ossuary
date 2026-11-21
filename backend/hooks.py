"""Gateway lifecycle hook: `on_startup(ctx)` registers the `revalidate` job kind and nothing else.

Host contract (KiroCrew 0.13.0, the gateway's job SDK): `ctx.job` is None unless the manifest grants
`permissions.jobs`; `ctx.job.register(kind, fn, *, cancellable=False, retention=0)` takes a synchronous
`fn(handle)` that runs on a worker thread and reads `handle.params`, a flat map of strings.
"""
from __future__ import annotations

import logging

from . import sweep, trace_store

log = logging.getLogger(__name__)

JOB_KIND = "revalidate"
RETENTION = 50
_registered: set = set()


def make_runner(data_dir):
    """The job body: one in-process Re-check of `params["claim"]`, deep when `params["rerun_tests"] == "true"`."""
    def run(handle):
        params = dict(handle.params)
        claim_id = params.get("claim", "")
        rerun = params.get("rerun_tests", "false") == "true"
        repo = trace_store.load_repo_path(data_dir)
        sweep.revalidate_claim(data_dir, repo, claim_id, rerun)
    return run


def on_startup(ctx) -> None:
    """Register the `revalidate` kind once per job SDK. A failure is logged and never raised to the gateway."""
    job = getattr(ctx, "job", None)
    if job is None:
        log.warning("ossuary: ctx.job is absent (no permissions.jobs); Re-check runs inline")
        return
    key = id(job)
    if key in _registered:
        return
    try:
        job.register(JOB_KIND, make_runner(ctx.data_dir), retention=RETENTION)
        _registered.add(key)
    except Exception:  # a startup hook must not take the gateway down
        log.exception("ossuary: registering the %s job kind failed", JOB_KIND)
