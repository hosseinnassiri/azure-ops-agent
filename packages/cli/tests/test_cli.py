from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from opsagent_agent.models import ModelConfigError
from opsagent_cli import agent, main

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


def test_graph_sync_needs_a_subscription(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AZURE_SUBSCRIPTION_ID", raising=False)
    result = runner.invoke(main.app, ["graph", "sync"])
    assert result.exit_code == 2
    assert "AZURE_SUBSCRIPTION_ID" in result.output


def test_graph_help_lists_commands() -> None:
    result = runner.invoke(main.app, ["graph", "--help"])
    assert result.exit_code == 0
    assert "migrate" in result.output
    assert "sync" in result.output


def test_answer_for_opa_and_hitl(monkeypatch: pytest.MonkeyPatch) -> None:
    def yes(*_a: object, **_k: object) -> bool:
        return True

    monkeypatch.setattr("typer.confirm", yes)
    assert agent.answer_for({"type": "approval"}, no_input=False) == {"decision": "approve"}
    hitl = agent.answer_for({"action_requests": [{}, {}]}, no_input=False)
    assert hitl == {"decisions": [{"type": "approve"}, {"type": "approve"}]}
    rejected = agent.answer_for({"type": "approval"}, no_input=True)
    assert rejected["decision"] == "reject"


def test_ask_setup_error_is_one_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def broken(*_a: object, **_k: object) -> object:
        raise ModelConfigError("OPSAGENT_FOUNDRY_ENDPOINT is not set")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "open_runtime", broken)
    result = runner.invoke(main.app, ["ask", "hi"])
    assert result.exit_code == 1
    assert "error: OPSAGENT_FOUNDRY_ENDPOINT is not set" in result.output
    assert "Traceback" not in result.output
