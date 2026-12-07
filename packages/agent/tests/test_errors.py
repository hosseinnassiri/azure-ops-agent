"""ToolErrorMiddleware: a failing tool reports to the model; control flow still propagates."""

from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphInterrupt

from opsagent_agent.errors import ERROR_PREFIX, MAX_ERROR_CHARS, ToolErrorMiddleware, error_text


class _Request:
    def __init__(self) -> None:
        self.tool_call: dict[str, Any] = {
            "name": "resource_graph_query",
            "args": {"query": "resources | order by name"},
            "id": "call_1",
        }


def _raise(exc: BaseException) -> Any:
    def handler(_req: Any) -> ToolMessage:
        raise exc

    return handler


def test_exception_becomes_error_tool_message() -> None:
    mw = ToolErrorMiddleware()
    msg = mw.wrap_tool_call(
        _Request(),  # pyright: ignore[reportArgumentType]
        _raise(ValueError("(BadRequest) Failed to resolve scalar expression named 'name'")),
    )
    assert isinstance(msg, ToolMessage)
    assert msg.status == "error"
    assert msg.tool_call_id == "call_1"
    assert msg.name == "resource_graph_query"
    text = str(msg.content)
    assert text.startswith(ERROR_PREFIX)
    assert "ValueError" in text
    assert "named 'name'" in text


def test_success_passes_through() -> None:
    ok = ToolMessage(content="rows", tool_call_id="call_1", name="resource_graph_query")
    mw = ToolErrorMiddleware()
    assert mw.wrap_tool_call(_Request(), lambda _r: ok) is ok  # pyright: ignore[reportArgumentType]


def test_interrupts_propagate() -> None:
    mw = ToolErrorMiddleware()
    with pytest.raises(GraphInterrupt):
        mw.wrap_tool_call(_Request(), _raise(GraphInterrupt(())))  # pyright: ignore[reportArgumentType]


async def test_async_exception_becomes_error_tool_message() -> None:
    async def handler(_req: Any) -> ToolMessage:
        raise TimeoutError("query timed out")

    msg = await ToolErrorMiddleware().awrap_tool_call(_Request(), handler)  # pyright: ignore[reportArgumentType]
    assert isinstance(msg, ToolMessage)
    assert msg.status == "error"
    assert "TimeoutError: query timed out" in str(msg.content)


def test_long_errors_are_trimmed() -> None:
    text = error_text("log_query", RuntimeError("x" * (MAX_ERROR_CHARS * 3)))
    assert "(truncated)" in text
    assert len(text) < MAX_ERROR_CHARS + 400
