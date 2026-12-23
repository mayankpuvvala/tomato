import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers import STACK_ENV, heal, make_team  # noqa: E402


@pytest.fixture(scope="session")
def stack():
    from tomato.devstack import DevStack

    with DevStack(env=dict(STACK_ENV)) as s:
        yield s


@pytest.fixture(autouse=True)
def _clean_mock(request):
    """Reset mock scripting before each test that uses the shared stack."""
    if "stack" in request.fixturenames:
        request.getfixturevalue("stack").mock_reset()
    yield


@pytest.fixture
def team(stack):
    return make_team(stack)


@pytest.fixture
def key(team):
    return team["api_key"]


@pytest.fixture
def healed(stack):
    """For tests that make providers fail: start and finish with closed breakers."""
    heal(stack)
    yield
    heal(stack)
