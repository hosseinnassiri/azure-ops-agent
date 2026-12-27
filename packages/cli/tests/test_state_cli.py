"""`opsagent pause`, `resume`, `runs list|continue`, parked approvals and jobs that refuse
to start while paused (M10 slice 1). Offline: file state under a temp folder."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain.agents import create_agent  # pyright: ignore[reportUnknownVariableType]
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from typer.testing import CliRunner

from opsagent_agent.authz import OpaAuthzMiddleware
from opsagent_agent.state import (
    CONTROL,
    RUNS,
    THREADS,
    FileDocs,
    PauseFlag,
    RunLog,
    RunState,
    ThreadRegistry,
    Transcripts,
)
from opsagent_cli import agent, main
from opsagent_core import Settings
from opsagent_core.interfaces import NullTracer
from opsagent_policy.models import AuthzInput, Decision

runner = CliRunner()


@pytest.fixture(autouse=True)
def _no_cosmos(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPSAGENT_COSMOS_ENDPOINT", raising=False)
    monkeypatch.chdir(tmp_path)


def test_pause_resume_and_list(tmp_path: Path) -> None:
    result = runner.invoke(main.app, ["pause", "bad deploy on refdata"])
    assert result.exit_code == 0, result.output
    assert "paused" in result.output
    listed = runner.invoke(main.app, ["runs", "list"])
    assert "bad deploy on refdata" in listed.output
    assert "no runs recorded" in listed.output
    assert runner.invoke(main.app, ["resume"]).output.strip() == "resumed"
    assert runner.invoke(main.app, ["resume"]).output.strip() == "was not paused"
    assert (tmp_path / ".opsagent/state/control/pause.json").is_file()


def test_jobs_do_not_start_while_paused(tmp_path: Path) -> None:
    PauseFlag(FileDocs(tmp_path / ".opsagent/state/control")).pause("freeze", "aramis")
    result = runner.invoke(main.app, ["jobs", "run", "drift-nightly"])
    assert result.exit_code == 0
    assert "job drift-nightly not started" in result.output
    assert "freeze" in result.output


approved: list[str] = []


@tool
def promote(environment: str) -> str:
    """Promote to an environment."""
    approved.append(environment)
    return f"promoted to {environment}"


class ToolFake(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


class FakeRuntime:
    def __init__(self, root: Path, graph: Any) -> None:
        docs = {n: FileDocs(root / ".opsagent/state" / n) for n in (THREADS, RUNS, CONTROL)}
        self.graph = graph
        self.tracer = NullTracer()
        self.change = None
        self.meter = None
        self.state = RunState(
            checkpointer=None,
            store=None,
            threads=ThreadRegistry(docs[THREADS], timedelta(minutes=10)),
            runs=RunLog(docs[RUNS]),
            pause=PauseFlag(docs[CONTROL]),
            transcripts=Transcripts(root / ".opsagent/transcripts", 30),
            backend="postgres",  # durable, so --park applies
        )


def _graph() -> Any:
    def decide(i: AuthzInput) -> Decision:
        return (
            Decision(allow=True)
            if i.context.approved
            else Decision(allow=True, requires_approval=True, reasons=["prd needs one approval"])
        )

    model = ToolFake(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[{"name": "promote", "args": {"environment": "prd"}, "id": "c1"}],
                ),
                AIMessage(content="Promoted pilot to prd."),
            ]
        )
    )
    return create_agent(
        model=model,
        tools=[promote],
        middleware=[OpaAuthzMiddleware(decide, requester="tester")],
        checkpointer=InMemorySaver(),
    )


def test_parked_approval_waits_then_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    approved.clear()
    rt = FakeRuntime(tmp_path, _graph())
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    out = agent.run_turn(rt, "promote pilot", "issue:42", settings, no_input=True, park=True)
    assert "opsagent runs continue issue:42" in out
    assert approved == []
    waiting = rt.state.runs.recent(thread_id="issue:42")
    assert [r["status"] for r in waiting] == ["waiting"]
    thread = rt.state.threads.get("issue:42")
    assert thread is not None
    assert thread["lease_owner"] is None  # free for the run that answers

    def yes(*_a: object, **_k: object) -> bool:
        return True

    monkeypatch.setattr("typer.confirm", yes)
    done = agent.run_turn(rt, None, "issue:42", settings, no_input=False, trigger="continue")
    assert "Promoted pilot to prd" in done
    assert approved == ["prd"]
    statuses = sorted(r["status"] for r in rt.state.runs.recent(thread_id="issue:42"))
    assert statuses == ["done", "waiting"]


def test_continue_without_a_waiting_approval_is_an_error(tmp_path: Path) -> None:
    rt = FakeRuntime(tmp_path, _graph())
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    with pytest.raises(agent.SetupError, match="not waiting"):
        agent.run_turn(rt, None, "nothing", settings, no_input=False)


def test_park_needs_durable_state(tmp_path: Path) -> None:
    approved.clear()
    rt = FakeRuntime(tmp_path, _graph())
    rt.state.backend = "memory"
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    out = agent.run_turn(rt, "promote pilot", "t", settings, no_input=True, park=True)
    assert "runs continue" not in out  # rejected, as without --park
    assert approved == []


def _park(
    rt: FakeRuntime, settings: Settings, thread: str = "run-1", issue: int | None = 42
) -> None:
    rt.state.runs.save  # noqa: B018 - the record below is what a parked fix run leaves
    out = agent.run_turn(rt, "promote pilot", thread, settings, no_input=True, park=True)
    assert "/approve" in out
    rec = rt.state.runs.recent(thread_id=thread)[0]
    rec["issue"] = issue
    rt.state.runs.docs.upsert(rec)


def test_a_parked_run_records_what_it_waits_for(tmp_path: Path) -> None:
    approved.clear()
    rt = FakeRuntime(tmp_path, _graph())
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    _park(rt, settings)
    waiting = rt.state.runs.waiting(issue=42)
    assert waiting is not None
    assert waiting["approval"]["tool"] == "promote"
    assert waiting["approval"]["args"] == {"environment": "prd"}
    assert rt.state.runs.waiting(issue=7) is None


def test_a_decision_answers_without_asking(tmp_path: Path) -> None:
    approved.clear()
    rt = FakeRuntime(tmp_path, _graph())
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    _park(rt, settings)
    done = agent.run_turn(
        rt, None, "run-1", settings, no_input=True, trigger="approval", decision=(True, "ok")
    )
    assert "Promoted pilot to prd" in done
    assert approved == ["prd"]
    assert rt.state.runs.waiting(issue=42) is None  # answered: nothing waits any more


def test_a_rejection_stops_the_action(tmp_path: Path) -> None:
    approved.clear()
    rt = FakeRuntime(tmp_path, _graph())
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    _park(rt, settings)
    agent.run_turn(rt, None, "run-1", settings, no_input=True, decision=(False, "not now"))
    assert approved == []


def _fixed(settings: Settings) -> Any:
    def load(_root: Path) -> Settings:
        return settings

    return load


def test_resume_run_finds_the_parked_run_and_answers_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from contextlib import contextmanager  # noqa: PLC0415

    approved.clear()
    rt = FakeRuntime(tmp_path, _graph())
    rt.notes = []  # pyright: ignore[reportAttributeAccessIssue]
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    _park(rt, settings)

    @contextmanager
    def open_runtime(*_a: object, **_k: object):
        yield rt

    monkeypatch.setattr("opsagent_agent.runtime.open_runtime", open_runtime)
    monkeypatch.setattr(agent, "load_settings", _fixed(settings))
    out = agent.resume_run(tmp_path, "run-1", decision=(True, "ok"))
    assert "Promoted pilot to prd" in out.answer
    assert approved == ["prd"]
    with pytest.raises(agent.SetupError, match="not waiting"):
        agent.resume_run(tmp_path, "run-1", decision=(True, "again"))  # answered already


def test_park_approvals_setting_parks_without_the_flag(tmp_path: Path) -> None:
    approved.clear()
    rt = FakeRuntime(tmp_path, _graph())
    settings = Settings(_env_file=None, park_approvals=True)  # pyright: ignore[reportCallIssue]
    out = agent.run_turn(rt, "promote pilot", "t9", settings, no_input=True)
    assert "/approve" in out
    assert approved == []
