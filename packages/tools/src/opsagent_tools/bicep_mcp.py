"""Bicep MCP server tools for change runs (backlog M2 "MCP wiring: Bicep").

The Bicep team's MCP server (NuGet ``Azure.Bicep.McpServer``, the same server the VS Code
Bicep extension ships) gives the author what a model gets wrong from memory: the current
Bicep best practices, the Azure Verified Module catalog with versions, resource type schemas
for an exact API version, and a deployment snapshot that evaluates a
.bicepparam file into the resources it would deploy, without Azure.

It runs inside the run's sandbox container (``local/sandbox``, pinned to the same version as
the Bicep CLI there) and is reached over stdio with ``docker exec -i``, so it sees exactly
the files the agent edits (``/workspace``) and needs nothing on the host. The agent is
synchronous (LangGraph ``stream``), so the MCP session lives on an event loop in a
background thread and each tool call waits for its result.

Only the tools in ``BICEP_MCP_TOOLS`` are exposed. Left out: build (``bicep_validate`` is the
one build check), format (it returns text; ``bicep format`` in the sandbox writes the file),
decompile (the agent does not take ARM JSON) and the Bicep extension (Microsoft Graph) tools.
File paths must stay under ``/workspace`` (also an OPA rule), so a tool that reads a file
cannot read the sandbox's credentials.
"""

import asyncio
import json
import logging
import os
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import PurePosixPath
from typing import IO, Any, TextIO, cast

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

log = logging.getLogger(__name__)

WORKSPACE = "/workspace"
SERVER = "/opt/opsagent/bin/bicep-mcp"

BICEP_MCP_TOOLS = frozenset(
    {
        "get_bicep_best_practices",
        "list_avm_metadata",
        "list_azure_resource_types",
        "get_azure_resource_type_schema",
        "get_file_references",
        "get_deployment_snapshot",
    }
)
"""Tools the agent may call. Names are the server's own (Bicep 0.49)."""

PATH_ARGS = ("filePath",)
"""Arguments that name a file in the sandbox. Relative paths are taken from /workspace."""

START_TIMEOUT = 120
CALL_TIMEOUT = 180


class McpError(RuntimeError):
    """The MCP server could not be started or did not answer."""


def workspace_path(value: str) -> str:
    """Absolute path under /workspace for a tool's file argument, or ToolException."""
    raw = value.strip()
    path = PurePosixPath(raw if raw.startswith("/") else f"{WORKSPACE}/{raw}")
    if ".." in path.parts or not (
        path == PurePosixPath(WORKSPACE) or PurePosixPath(WORKSPACE) in path.parents
    ):
        raise ToolException(f"'{value}' is outside {WORKSPACE}; give a path in the worktree")
    return str(path)


def render_result(result: types.CallToolResult) -> str:
    """The text the model sees. A structured result with one text field (best practices,
    a schema, formatted content) is returned as that text, so Markdown and JSON stay
    readable; other structured results as compact JSON; otherwise the text blocks."""
    structured = cast(Mapping[str, Any] | None, result.structuredContent)
    if structured:
        values = list(structured.values())
        if len(values) == 1 and isinstance(values[0], str):
            return values[0]
        return json.dumps(structured, separators=(",", ":"))
    texts = [c.text for c in result.content if isinstance(c, types.TextContent)]
    return "\n".join(texts)


@dataclass
class McpStdioClient:
    """One MCP server process over stdio, usable from synchronous code.

    The session is opened and closed by one task on a private event loop (anyio requires
    that), and calls are submitted to that loop from the caller's thread."""

    command: str
    """The server's executable, or its https URL for a remote server (streamable HTTP)."""
    args: Sequence[str] = ()
    env: Mapping[str, str] | None = None
    start_timeout: float = START_TIMEOUT
    call_timeout: float = CALL_TIMEOUT
    tools: list[types.Tool] = field(default_factory=list[types.Tool], init=False)
    instructions: str | None = field(default=None, init=False)
    _loop: asyncio.AbstractEventLoop | None = field(default=None, init=False, repr=False)
    _thread: threading.Thread | None = field(default=None, init=False, repr=False)
    _session: ClientSession | None = field(default=None, init=False, repr=False)
    _stop: asyncio.Event | None = field(default=None, init=False, repr=False)
    _done: Future[None] | None = field(default=None, init=False, repr=False)
    _errlog: IO[str] | None = field(default=None, init=False, repr=False)

    def start(self) -> None:
        # The server's stderr (start-up noise) is dropped: stdout carries the protocol and
        # errors come back as tool results.
        self._errlog = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - closed in stop
        loop = asyncio.new_event_loop()
        self._loop = loop
        self._thread = threading.Thread(
            target=loop.run_forever, name=f"mcp-{os.path.basename(self.command)}", daemon=True
        )
        self._thread.start()
        ready: Future[None] = Future()
        self._done = asyncio.run_coroutine_threadsafe(self._main(ready), loop)
        try:
            ready.result(timeout=self.start_timeout)
        except Exception as exc:
            self.stop()
            raise McpError(f"MCP server '{self.command}' did not start: {exc}") from exc

    @property
    def remote(self) -> bool:
        return self.command.startswith("https://")

    def _transport(self) -> Any:
        if self.remote:
            return streamable_http_client(self.command)
        params = StdioServerParameters(
            command=self.command,
            args=list(self.args),
            env={**os.environ, **self.env} if self.env is not None else None,
        )
        return stdio_client(params, errlog=cast(TextIO, self._errlog))

    async def _main(self, ready: Future[None]) -> None:
        try:
            async with (
                self._transport() as streams,
                ClientSession(streams[0], streams[1]) as session,
            ):
                init = await session.initialize()
                self.instructions = init.instructions
                self.tools = (await session.list_tools()).tools
                self._session = session
                self._stop = asyncio.Event()
                ready.set_result(None)
                await self._stop.wait()
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
                return
            raise
        finally:
            self._session = None

    def call(self, name: str, arguments: Mapping[str, Any]) -> types.CallToolResult:
        session, loop = self._session, self._loop
        if session is None or loop is None:
            raise McpError("MCP server is not running")
        future = asyncio.run_coroutine_threadsafe(
            session.call_tool(
                name, dict(arguments), read_timeout_seconds=timedelta(seconds=self.call_timeout)
            ),
            loop,
        )
        try:
            return future.result(timeout=self.call_timeout + 10)
        except TimeoutError as exc:
            future.cancel()
            raise McpError(f"{name} timed out after {self.call_timeout:.0f} s") from exc

    def stop(self) -> None:
        loop = self._loop
        if loop is None:
            return
        stop = self._stop
        if stop is not None:
            loop.call_soon_threadsafe(stop.set)
        if self._done is not None:
            try:
                self._done.result(timeout=15)
            except Exception as exc:
                log.debug("MCP session closed with %r", exc)
        loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)
        loop.close()
        if self._errlog is not None:
            self._errlog.close()
        self._loop = self._thread = self._stop = self._done = self._errlog = None

    def __enter__(self) -> "McpStdioClient":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def sandbox_bicep_mcp(container: str, docker: str = "docker") -> McpStdioClient:
    """The Bicep MCP server inside a run's sandbox container."""
    return bicep_mcp_client([docker, "exec", "-i", "--workdir", WORKSPACE, container, SERVER])


def bicep_mcp_client(argv: Sequence[str]) -> McpStdioClient:
    """The Bicep MCP server started by ``argv`` (a sandbox's ``stdio_command(SERVER)``)."""
    return McpStdioClient(command=argv[0], args=list(argv[1:]))


def make_mcp_tools(
    client: McpStdioClient,
    allowed: Mapping[str, str],
    *,
    server: str,
    path_args: Sequence[str] = (),
    max_chars: int | None = None,
) -> list[BaseTool]:
    """LangChain tools for the allowed tools the server lists. ``allowed`` maps the server's
    tool name to the name the agent sees (and OPA authorizes). Server errors and bad paths
    come back to the model as the tool's error text. ``max_chars`` cuts long results (docs
    pages) so one call cannot fill the context."""

    def make(spec: types.Tool, exposed: str) -> BaseTool:
        name = spec.name

        def run(**kwargs: Any) -> str:
            args = {k: v for k, v in kwargs.items() if v is not None}
            for key in path_args:
                if isinstance(args.get(key), str):
                    args[key] = workspace_path(args[key])
            try:
                result = client.call(name, args)
            except McpError as exc:
                raise ToolException(str(exc)) from exc
            text = render_result(result)
            if result.isError:
                raise ToolException(text or f"{exposed} failed")
            if max_chars is not None and len(text) > max_chars:
                text = text[:max_chars] + f"\n[cut at {max_chars} characters]"
            return text

        return StructuredTool(
            name=exposed,
            description=(spec.description or exposed).strip(),
            args_schema=dict(spec.inputSchema),
            func=run,
            handle_tool_error=True,
        )

    tools = [make(t, allowed[t.name]) for t in client.tools if t.name in allowed]
    missing = sorted(set(allowed.values()) - {t.name for t in tools})
    if missing:
        log.warning("%s does not list: %s", server, ", ".join(missing))
    return tools


def make_bicep_mcp_tools(
    client: McpStdioClient, allowed: frozenset[str] = BICEP_MCP_TOOLS
) -> list[BaseTool]:
    """The Bicep MCP server's allowed tools, under their own names."""
    return make_mcp_tools(
        client, {t: t for t in allowed}, server="Bicep MCP server", path_args=PATH_ARGS
    )
