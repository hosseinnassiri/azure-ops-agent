from collections.abc import Iterator
from typing import Any

import pytest
from langchain.agents import create_agent  # pyright: ignore[reportUnknownVariableType]
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from opsagent_agent.authz import OpaAuthzMiddleware
from opsagent_core import Environment
from opsagent_policy.models import AuthzInput, Decision


class ToolFake(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


def _messages(env: str) -> Iterator[AIMessage]:
    yield AIMessage(
        content="",
        tool_calls=[{"name": "promote", "args": {"environment": env}, "id": "c1"}],
    )
    yield AIMessage(content="done")


ran: list[str] = []


@tool
def promote(environment: str) -> str:
    """Promote to an environment."""
    ran.append(environment)
    return f"promoted {environment}"


class Recorder:
    """Returns ``first`` until the call is approved, then ``after``. The node replays on
    resume, so OPA sees the unapproved call again before the approved one."""

    def __init__(self, first: Decision, after: Decision | None = None) -> None:
        self.first, self.after = first, after or Decision(allow=True)
        self.inputs: list[AuthzInput] = []

    def __call__(self, authz_input: AuthzInput) -> Decision:
        self.inputs.append(authz_input)
        return self.after if authz_input.context.approved else self.first


def _agent(decide: Recorder, env: str) -> Any:
    return create_agent(
        model=ToolFake(messages=_messages(env)),
        tools=[promote],
        middleware=[OpaAuthzMiddleware(decide, requester="tester")],
        checkpointer=InMemorySaver(),
    )


CFG: RunnableConfig = {
    "configurable": {"thread_id": "t1"},
    "metadata": {"run_id": "r1", "trigger": "chat"},
}


@pytest.fixture(autouse=True)
def _reset() -> None:
    ran.clear()


def _tool_msgs(state: dict[str, Any]) -> list[ToolMessage]:
    return [m for m in state["messages"] if isinstance(m, ToolMessage)]


def test_allowed_call_runs_and_carries_run_info() -> None:
    decide = Recorder(Decision(allow=True))
    out = _agent(decide, "dev").invoke({"messages": [{"role": "user", "content": "go"}]}, CFG)
    assert ran == ["dev"]
    sent = decide.inputs[0]
    assert sent.tool.name == "promote"
    assert sent.target.environment == Environment.DEV
    assert sent.run.id == "r1"
    assert sent.run.requester == "tester"
    assert _tool_msgs(out)[0].content == "promoted dev"


def test_denied_call_does_not_run() -> None:
    decide = Recorder(Decision(allow=False, reasons=["agent identity cannot write prod"]))
    out = _agent(decide, "prod").invoke({"messages": [{"role": "user", "content": "go"}]}, CFG)
    assert ran == []
    msg = _tool_msgs(out)[0]
    assert msg.status == "error"
    assert "agent identity cannot write prod" in str(msg.content)


def test_prod_waits_for_approval_then_runs() -> None:
    decide = Recorder(
        Decision(allow=True, requires_approval=True, reasons=["prod needs one approval"])
    )
    agent = _agent(decide, "prod")
    agent.invoke({"messages": [{"role": "user", "content": "go"}]}, CFG)
    state = agent.get_state(CFG)
    assert ran == []
    (pending,) = state.interrupts
    assert pending.value["type"] == "approval"
    assert pending.value["reasons"] == ["prod needs one approval"]
    agent.invoke(Command(resume={"decision": "approve"}), CFG)
    assert ran == ["prod"]
    assert decide.inputs[-1].context.approved is True


def test_rejected_approval_returns_reason() -> None:
    decide = Recorder(Decision(allow=True, requires_approval=True))
    agent = _agent(decide, "prod")
    agent.invoke({"messages": [{"role": "user", "content": "go"}]}, CFG)
    out = agent.invoke(Command(resume={"decision": "reject", "reason": "not today"}), CFG)
    assert ran == []
    assert "not today" in str(_tool_msgs(out)[0].content)


def test_unreachable_opa_fails_closed() -> None:
    mw = OpaAuthzMiddleware.from_url("http://127.0.0.1:9")
    agent = create_agent(
        model=ToolFake(messages=_messages("dev")),
        tools=[promote],
        middleware=[mw],
        checkpointer=InMemorySaver(),
    )
    out = agent.invoke({"messages": [{"role": "user", "content": "go"}]}, CFG)
    assert ran == []
    assert _tool_msgs(out)[0].status == "error"
