from pathlib import Path

import pytest

from opsagent_agent.testing import REQUIRE_OPA_ENV, opa_binary, opa_required

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO


@pytest.fixture(scope="session")
def opa() -> str:
    """Path to ``opa``. Skips without it, unless OPSAGENT_REQUIRE_OPA=1 (CI) fails instead."""
    path = opa_binary()
    if path is None:
        msg = "opa is not on PATH (install it to run the policy-backed agent tests)"
        if opa_required():
            pytest.fail(f"{msg}; {REQUIRE_OPA_ENV} is set")
        pytest.skip(msg)
    return path
