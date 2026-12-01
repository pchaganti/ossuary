"""Pick an interpreter the app can actually run on, because the gateway's `python3` may be older.

On 0.14.0 the enable step runs `python3 scripts/register_hooks.py` from `/bin/bash -c` with the host's minimal
environment, and on a Mac with Xcode installed that resolves to **3.9.6**. The backend imports `StrEnum` (3.11),
so `index_repo.py` died, the `|| true` in `onEnable` hid it, and `register_hooks.py` wrote both hook commands
pointing at the 3.9 interpreter, which makes the hooks inert for the same reason. Nothing printed. This module
re-executes the script under a newer interpreter before any of that can happen.

Standard library only, and it must stay importable by 3.9, since 3.9 is the thing that runs it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

MINIMUM = (3, 11)
CANDIDATES = ("python3.13", "python3.12", "python3.11", "python3")
# The gateway ships its own interpreter; it is the one the app already runs on inside the process.
APP_PYTHON = "/Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12"


def needs_upgrade(version_info=MINIMUM, minimum: tuple = MINIMUM) -> bool:
    return tuple(version_info)[:2] < minimum


def _is_new_enough(exe: str, minimum: tuple) -> bool:
    probe = subprocess.run([exe, "-c", "import sys; print(tuple(sys.version_info[:2]) >= %r)" % (minimum,)],
                           capture_output=True, text=True)
    return probe.returncode == 0 and probe.stdout.strip() == "True"


def find_newer(minimum: tuple = MINIMUM) -> str | None:
    """The first interpreter on PATH, then the gateway's own, that satisfies `minimum`."""
    seen = []
    for name in CANDIDATES:
        exe = shutil.which(name)
        if exe and exe not in seen:
            seen.append(exe)
    if os.access(APP_PYTHON, os.X_OK):
        seen.append(APP_PYTHON)
    for exe in seen:
        if _is_new_enough(exe, minimum):
            return exe
    return None


def ensure(minimum: tuple = MINIMUM) -> None:
    """Re-exec this script under a newer interpreter, or exit with a message that says what to install."""
    if not needs_upgrade(sys.version_info, minimum):
        return
    exe = find_newer(minimum)
    want = ".".join(str(n) for n in minimum)
    if exe is None:
        sys.exit(f"ossuary: this needs Python {want} or newer, and this one is {sys.version.split()[0]}; "
                 f"nothing was written")
    os.execv(exe, [exe] + sys.argv)
