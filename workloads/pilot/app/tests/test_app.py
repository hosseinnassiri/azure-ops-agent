import pytest
from fastapi.testclient import TestClient

from pilot_api import checks, main


@pytest.fixture
def client() -> TestClient:
    return TestClient(main.create_app())


def test_healthz(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readyz_skips_unconfigured_dependencies(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KEY_VAULT_URI", raising=False)
    monkeypatch.delenv("PGHOST", raising=False)
    r = client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    assert {c["status"] for c in body["checks"].values()} == {"skipped"}


def test_readyz_503_when_a_check_fails(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(checks.CHECKS, "keyVault", lambda: checks.CheckResult("ok", "", 3))
    monkeypatch.setitem(
        checks.CHECKS, "postgres", lambda: checks.CheckResult("failed", "timeout", 5000)
    )
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["postgres"] == {"status": "failed", "detail": "timeout", "ms": 5000}


def test_check_failure_is_captured() -> None:
    def boom() -> str:
        raise RuntimeError("no route to host\nsecond line")

    result = checks._timed(boom)
    assert result.status == "failed"
    assert result.detail == "RuntimeError: no route to host"


def test_version(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENVIRONMENT", "dev")
    assert client.get("/version").json()["environment"] == "dev"
