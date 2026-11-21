"""Collection and the negative-control switch for the dossier section 9 property files.

The files are named property_NN_*.py so they read as the nine properties rather than as ordinary tests; this hook
collects them. `--negative-control` swaps in one stub from negative_controls.py for the whole run.
"""
import pytest

from tests.properties import _common, negative_controls


def pytest_collect_file(file_path, parent):
    if file_path.suffix == ".py" and file_path.name.startswith("property_"):
        return pytest.Module.from_parent(parent, path=file_path)
    return None


def pytest_configure(config):
    _common.MAX_EXAMPLES = config.getoption("--property-examples")


@pytest.fixture(autouse=True)
def negative_control(request, monkeypatch):
    which = request.config.getoption("--negative-control")
    if which:
        negative_controls.install(which, monkeypatch)
    yield which
