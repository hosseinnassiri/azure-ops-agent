import httpx
import pytest
from typer.testing import CliRunner

from opsagent_cli import main

runner = CliRunner()


def _patch_get(monkeypatch: pytest.MonkeyPatch, response: httpx.Response) -> None:
    def fake_get(url: str, timeout: float) -> httpx.Response:
        del timeout
        response.request = httpx.Request("GET", url)
        return response

    monkeypatch.setattr(httpx, "get", fake_get)


def test_health_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get(monkeypatch, httpx.Response(200, json={"status": "ok"}))
    result = runner.invoke(main.app, ["health", "--api-url", "http://x"])
    assert result.exit_code == 0
    assert "ok" in result.output


def test_health_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get(monkeypatch, httpx.Response(503))
    result = runner.invoke(main.app, ["health", "--api-url", "http://x"])
    assert result.exit_code == 1


def test_version_shows_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get(monkeypatch, httpx.Response(200, json={"version": "0.1.0", "region": None}))
    result = runner.invoke(main.app, ["version"])
    assert result.exit_code == 0
    assert "region: (not set)" in result.output
