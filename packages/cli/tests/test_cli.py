import io
import sys
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

import opsagent_cli
from opsagent_cli import agent, feedback, main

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
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPSAGENT_FOUNDRY_ENDPOINT", raising=False)
    result = runner.invoke(main.app, ["ask", "hi"])
    assert result.exit_code == 1
    assert "error: OPSAGENT_FOUNDRY_ENDPOINT is not set" in result.output
    assert "Traceback" not in result.output


def test_stdout_is_utf8_even_on_a_legacy_code_page(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    opsagent_cli._utf8_stdio()  # pyright: ignore[reportPrivateUsage]
    sys.stdout.write("Here\u2019s")
    sys.stdout.flush()
    assert raw.getvalue() == "Here\u2019s".encode()


def test_jobs_serve_once_starts_due_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "agent-config").mkdir()
    (tmp_path / "agent-config" / "jobs.yaml").write_text(
        "jobs:\n  - name: alert-triage\n    cron: '* * * * *'\n"
    )
    launched: list[tuple[str, Path]] = []

    class Proc:
        def poll(self) -> int | None:
            return None

        def kill(self) -> None:
            pass

    def launch(job: object, log_path: Path) -> Proc:
        launched.append((getattr(job, "name", ""), log_path))
        return Proc()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(feedback, "_launch", launch)
    result = runner.invoke(main.app, ["jobs", "serve", "--once"])
    assert result.exit_code == 0, result.output
    assert [name for name, _ in launched] == ["alert-triage"]
    assert launched[0][1].parent == tmp_path / ".opsagent" / "logs"
    assert (tmp_path / ".opsagent" / "jobs-state.json").exists()


def test_jobs_serve_rejects_unknown_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "agent-config").mkdir()
    (tmp_path / "agent-config" / "jobs.yaml").write_text(
        "jobs:\n  - name: nope\n    cron: '* * * * *'\n"
    )
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(main.app, ["jobs", "serve", "--once"])
    assert result.exit_code != 0
    assert "unknown jobs" in result.output
