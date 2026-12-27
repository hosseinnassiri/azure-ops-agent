from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from opsagent_agent import create_orchestrator, load_agent_config
from opsagent_agent.authz import OpaAuthzMiddleware
from opsagent_agent.errors import ToolErrorMiddleware
from opsagent_agent.models import ModelConfigError, chat_model, foundry_model_factory
from opsagent_agent.orchestrator import build_subagents
from opsagent_agent.runtime import open_runtime
from opsagent_agent.tracing import make_tracer
from opsagent_core import ModelRole, Settings
from opsagent_core.interfaces import NullTracer
from opsagent_policy.models import AuthzInput, Decision


class ToolFake(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


REPO = Path(__file__).resolve().parents[3]


def _bare(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # pyright: ignore[reportCallIssue]


def test_foundry_needs_an_endpoint() -> None:
    with pytest.raises(ModelConfigError, match="FOUNDRY_ENDPOINT"):
        chat_model("azure_openai:gpt-5.4", _bare())


def test_foundry_model_uses_deployment_and_entra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("opsagent_agent.models._token_provider", lambda: lambda: "tok")
    settings = _bare(foundry_endpoint="https://ais-opsagent.openai.azure.com/")
    factory = foundry_model_factory(settings)
    model: Any = factory(ModelRole.ORCHESTRATOR)
    assert model.deployment_name == "gpt-5.4"
    assert factory(ModelRole.ORCHESTRATOR) is model  # cached per spec
    assert model.openai_api_key is None


def test_tracer_defaults_to_null() -> None:
    assert isinstance(make_tracer(_bare()), NullTracer)


def test_subagents_get_the_same_middleware() -> None:
    cfg = load_agent_config(REPO / "agent-config")
    mw = OpaAuthzMiddleware(lambda _: Decision(allow=True))
    subs = build_subagents(cfg, lambda _: "openai:gpt-x", {}, [mw])
    for s in subs:
        chain = list(s.get("middleware") or [])
        assert chain[:-1] == [mw]
        assert isinstance(chain[-1], ToolErrorMiddleware)


def test_orchestrator_tool_calls_go_through_opa() -> None:
    seen: list[AuthzInput] = []
    hits: list[str] = []

    @tool
    def graph_query(cypher: str) -> str:
        """Read-only Cypher."""
        hits.append(cypher)
        return "[]"

    def deny(i: AuthzInput) -> Decision:
        seen.append(i)
        return Decision(allow=False, reasons=["test says no"])

    model = ToolFake(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[{"name": "graph_query", "args": {"cypher": "RETURN 1"}, "id": "a"}],
                ),
                AIMessage(content="ok"),
            ]
        )
    )
    cfg = load_agent_config(REPO / "agent-config")
    graph = create_orchestrator(
        cfg,
        _bare(),
        model_for=lambda _: model,
        tools=[graph_query],
        checkpointer=InMemorySaver(),
        middleware=[OpaAuthzMiddleware(deny)],
    )
    out = graph.invoke(
        {"messages": [{"role": "user", "content": "q"}]}, {"configurable": {"thread_id": "x"}}
    )
    assert hits == []
    assert [i.tool.name for i in seen] == ["graph_query"]
    msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert "test says no" in str(msgs[0].content)


def test_runtime_reports_what_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("opsagent_agent.models._token_provider", lambda: lambda: "tok")
    settings = _bare(foundry_endpoint="https://ais-opsagent.openai.azure.com/")
    with open_runtime(settings, REPO) as rt:
        assert [t.name for t in rt.tools] == [
            "schedule_wakeup"
        ]  # the only tool with nothing set up
        assert any("POSTGRES_URI" in n for n in rt.notes)
        assert any("NEO4J_PASSWORD" in n for n in rt.notes)
        assert any("AZURE_SUBSCRIPTION_ID" in n for n in rt.notes)
        assert rt.graph is not None
