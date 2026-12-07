"""Tool errors go back to the model, not up to the caller.

LangGraph's tool node only turns ``ToolInvocationError`` (bad arguments) into a tool
message; any other exception a tool raises (an Azure ``HttpResponseError`` for an invalid
KQL query, a Neo4j ``CypherSyntaxError``, a timeout) ends the whole run. A model that
writes a bad query should see the error and fix the query, so this middleware catches the
exception and returns it as an error ``ToolMessage``.

Interrupts and other LangGraph control flow (``GraphBubbleUp``) still propagate, so OPA
approval pauses and subagent hand-offs work as before.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

log = logging.getLogger("opsagent.tools")

ERROR_PREFIX = "tool error"
MAX_ERROR_CHARS = 2000


def error_text(tool: str, exc: BaseException) -> str:
    """What the model sees: the tool, the exception type and its message, trimmed."""
    detail = " ".join(str(exc).split()) or "no details"
    if len(detail) > MAX_ERROR_CHARS:
        detail = detail[:MAX_ERROR_CHARS] + " ... (truncated)"
    return (
        f"{ERROR_PREFIX}: {tool} failed with {type(exc).__name__}: {detail}\n"
        "Fix the arguments (for a query: check column names after project/extend) and try "
        "again, or answer with what you have."
    )


class ToolErrorMiddleware(AgentMiddleware):  # pyright: ignore[reportMissingTypeArgument]
    """Returns a tool's exception to the model as an error tool message."""

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        try:
            return handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            return self._error(request, exc)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        try:
            return await handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            return self._error(request, exc)

    @staticmethod
    def _error(request: ToolCallRequest, exc: Exception) -> ToolMessage:
        name = request.tool_call["name"]
        log.warning("tool %s failed: %s: %s", name, type(exc).__name__, exc)
        return ToolMessage(
            content=error_text(name, exc),
            tool_call_id=str(request.tool_call.get("id") or ""),
            name=name,
            status="error",
        )
