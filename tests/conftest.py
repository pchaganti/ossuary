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
