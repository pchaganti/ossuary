"""The nightly revalidation, run by the host as `"script": "scripts/nightly_sweep.py:run"`.

`run(ctx)` finds the app root from this file, reads `repoPath` from `<app root>/data/config.json`, and calls
`backend.sweep.run_sweep`. A quiet night returns and sends nothing. A night where a claim died raises
`Report(summary)`. An unconfigured install raises `Skip()`. Any other failure raises, which marks the run failed.
This is the only file outside the hook modules that imports `kiro_crew`, and only for `Report` and `Skip`.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent


def _summary_text(summary: dict) -> str:
    died = ", ".join(summary["died"])
    return (f"Ossuary nightly sweep at {summary['head'][:7]}: {summary['newly_dead']} claim(s) died ({died}); "
            f"{summary['checked']} checked, {summary['deep_checked']} deep-checked, {len(summary['errors'])} error(s).")


def run(ctx) -> None:
    from kiro_crew.cron_script import Report, Skip

    if str(APP_ROOT) not in sys.path:
        sys.path.insert(0, str(APP_ROOT))
    from backend import sweep, trace_store

    data_dir = APP_ROOT / "data"
    try:
        repo = json.loads((data_dir / "config.json").read_text(encoding="utf-8")).get("repoPath")
    except FileNotFoundError:
        repo = None
    if not isinstance(repo, str) or not repo.strip():
        raise Skip()
    summary = sweep.run_sweep(trace_store.store_path(data_dir), repo, data_dir)
    if summary["died"]:
        raise Report(_summary_text(summary))
