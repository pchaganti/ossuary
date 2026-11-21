"""Shared fixtures. Hypothesis runs without a database so no files are written to the clone."""
import pytest
from hypothesis import HealthCheck, settings

from tests.gitrepo import GitRepo

settings.register_profile("ossuary", deadline=None, max_examples=60, database=None,
                          suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
settings.load_profile("ossuary")


@pytest.fixture
def repo(tmp_path):
    return GitRepo(tmp_path / "repo")


def pytest_addoption(parser):
    """Options for tests/properties. They live here because pytest reads options only from the first conftest."""
    group = parser.getgroup("ossuary properties")
    group.addoption("--property-examples", type=int, default=25,
                    help="Hypothesis max_examples for tests/properties (default 25)")
    group.addoption("--negative-control", choices=("validate-valid", "recall-flat"), default=None,
                    help="run tests/properties against a deliberately broken stub (tests/properties/negative_controls.py)")
