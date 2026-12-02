"""The interpreter guard: the gateway's `python3` was 3.9.6 and the backend needs 3.11.

On 0.14.0 the enable step runs the lifecycle scripts from `/bin/bash -c` with the host's minimal environment. On a
machine with Xcode installed, `python3` there is 3.9.6, so the index died on `StrEnum`, `|| true` hid it, and both
hooks were registered against an interpreter that cannot import the handler. These tests pin the choice and the
order of the call, because a guard that runs after the import guards nothing.
"""
import sys
from pathlib import Path

from scripts import _interpreter as li

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def test_a_python_older_than_311_is_upgraded_and_311_is_not():
    assert li.needs_upgrade((3, 9, 6)) is True
    assert li.needs_upgrade((3, 10, 14)) is True
    assert li.needs_upgrade((3, 11, 0)) is False
    assert li.needs_upgrade((3, 13, 13)) is False


def test_the_chosen_interpreter_really_is_new_enough():
    exe = li.find_newer()
    assert exe, "no interpreter on this machine satisfies the backend"
    assert li._is_new_enough(exe, li.MINIMUM)


def test_the_recorded_interpreter_is_the_apps_own_when_it_is_installed():
    """A stored command should name an interpreter the app keeps, not whatever `python3` means on PATH."""
    app = li.gateway_python()
    assert li.preferred() == (app or sys.executable)
    assert li._is_new_enough(li.preferred(), li.MINIMUM)


def test_ensure_returns_immediately_on_a_supported_interpreter():
    li.ensure()          # would exec away, and the test would never return
    assert not li.needs_upgrade()


def test_both_lifecycle_scripts_guard_before_they_touch_the_backend():
    """`index_repo.py` imports the backend at module level, so the guard has to precede that import."""
    for name in ("index_repo.py", "register_hooks.py"):
        source = (SCRIPTS / name).read_text()
        guard, backend = source.index("ensure()"), source.find("from backend")
        assert guard != -1, f"{name} never calls ensure()"
        assert backend == -1 or guard < backend, f"{name} imports the backend before the guard"
