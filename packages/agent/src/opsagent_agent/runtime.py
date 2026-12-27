"""Wires the local-first agent: Foundry models, OPA middleware, durable run state
(checkpointer, store, thread registry, pause flag: opsagent_agent.state), the estate graph
(Neo4j), read-only Azure tools and tracing. A change run (M3) adds a Git worktree, its Docker
code sandbox as the filesystem backend, skills, the change tools and the Bicep MCP server
running in that sandbox.

Pieces that are not configured yet are left out with a note, so the agent still starts
(for example before stk-opsagent exists there is no Log Analytics workspace).
"""

import logging
import os
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from azure.monitor.query import LogsQueryClient, LogsQueryStatus
from deepagents.backends.protocol import ExecuteResponse
from langchain_core.tools import BaseTool

from opsagent_agent.authz import OpaAuthzMiddleware
from opsagent_agent.budget import TokenBudgetMiddleware, TokenMeter, open_meter
from opsagent_agent.config import load_agent_config
from opsagent_agent.learning import LessonMiddleware
from opsagent_agent.models import FoundryEmbedder, foundry_model_factory
from opsagent_agent.orchestrator import create_orchestrator
from opsagent_agent.state import PauseMiddleware, RunState, open_state
from opsagent_agent.tracing import make_tracer
from opsagent_agent.wakeups import open_scheduler
from opsagent_core import Settings
from opsagent_core.interfaces import Tracer
from opsagent_graph.store import Neo4jGraph, open_driver
from opsagent_graph.sync.azure import ResourceGraph, credential
from opsagent_tools import (
    AZURE_MCP_SERVER,
    BICEP_MCP_SERVER,
    ChangeContext,
    ChangeWorkspace,
    DockerSandbox,
    LocalSandbox,
    McpError,
    McpStdioClient,
    Sandbox,
    SandboxSpec,
    arm_client,
    azure_mcp_client,
    bicep_mcp_client,
    learn_mcp,
    make_azure_mcp_tools,
    make_azure_tools,
    make_bicep_mcp_tools,
    make_change_tools,
    make_design_tools,
    make_graph_tools,
    make_health_tools,
    make_learn_mcp_tools,
    make_wakeup_tool,
    teardown_sandbox,
)

log = logging.getLogger(__name__)


SKILLS = "/workspace/agent-config/skills/"


@dataclass
class ChangeSession:
    """One change run: its worktree, its sandbox and the context its tools share."""

    sandbox: Sandbox
    ctx: ChangeContext


@dataclass
class AgentRuntime:
    graph: Any
    tracer: Tracer
    tools: list[BaseTool]
    notes: list[str] = field(default_factory=list[str])
    change: ChangeSession | None = None
    meter: TokenMeter | None = None
    state: RunState | None = None


def sandbox_env(settings: Settings) -> dict[str, str]:
    """Environment for a sandbox container: the agent's Azure sign-in (certificate mounted
    separately) and the values the .bicepparam files read with readEnvironmentVariable."""
    env = {
        k: v
        for k in (
            "AZURE_CLIENT_ID",
            "AZURE_TENANT_ID",
            "AZURE_SUBSCRIPTION_ID",
            "OPSAGENT_OWNER",
            "OPSAGENT_COST_CENTER",
            "OPSAGENT_LOCATION",
        )
        if (v := os.environ.get(k))
    }
    env["OPSAGENT_SANDBOX_RG"] = settings.sandbox_resource_group
    return env


def _certificate() -> Path | None:
    cert = os.environ.get("AZURE_CLIENT_CERTIFICATE_PATH")
    return Path(cert) if cert and Path(cert).is_file() else None


@contextmanager
def open_sandbox(
    settings: Settings,
    repo_root: Path,
    run_id: str,
    *,
    keep: bool = False,
    scratch_branch: bool = False,
) -> Generator[tuple[ChangeWorkspace, Sandbox]]:
    """Worktree of origin/<change_base> on agent/<run_id> and a sandbox container on it,
    signed in as sp-opsagent-local when local/.env has its certificate. ``scratch_branch``
    deletes the local branch afterwards (runs that never push)."""
    ws = ChangeWorkspace(repo_root, run_id, base=settings.change_base)
    ws.create()
    try:
        spec = SandboxSpec(
            run_id=run_id,
            workspace=ws.path,
            policies=ws.policies,
            certificate=_certificate(),
            env=sandbox_env(settings),
            image=settings.sandbox_image,
        )
        sandbox: Sandbox = (
            LocalSandbox(spec) if settings.sandbox_backend == "local" else DockerSandbox(spec)
        )
        with sandbox:
            yield ws, sandbox
    finally:
        if not keep:
            ws.remove(delete_branch=scratch_branch)


def protected_paths(repo_root: Path) -> tuple[str, ...]:
    """goals.protected_paths from policies/data/config.yaml (read from the clone, which is
    main: a run cannot edit what it is checked against)."""
    import yaml  # noqa: PLC0415

    path = repo_root / "policies" / "data" / "config.yaml"
    try:
        data = cast(dict[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except (OSError, yaml.YAMLError):
        return ()
    config = cast(dict[str, Any], data.get("opsagent_config") or {})
    goals = cast(dict[str, Any], config.get("goals") or {})
    return tuple(str(p) for p in cast(list[Any], goals.get("protected_paths") or []))


@contextmanager
def open_change_session(
    settings: Settings,
    repo_root: Path,
    run_id: str,
    *,
    keep: bool = False,
    dry_run: bool = False,
    issue: int | None = None,
    design: bool = False,
) -> Generator[ChangeSession]:
    """Worktree of origin/<change_base> on agent/<run_id>, and a sandbox container on it.
    ``dry_run`` renders the pull request instead of opening it. ``issue`` is the finding a
    fix run works on (M5). ``design`` makes it a design run (M6): design tools instead of
    change tools. When the run ends, its sandbox stack is deleted unless ``keep``
    is set (then it lives until it expires)."""
    with open_sandbox(settings, repo_root, run_id, keep=keep) as (ws, sandbox):
        ctx = ChangeContext(
            run_id=run_id,
            workspace=ws,
            auto_merge=settings.change_auto_merge,
            dry_run=dry_run,
            issue=issue,
            design=design,
            protected_paths=protected_paths(repo_root),
        )
        try:
            yield ChangeSession(sandbox=sandbox, ctx=ctx)
        finally:
            # Delete the run's sandbox stack while the container (and its Azure sign-in)
            # is still up. --keep leaves it for inspection until it expires.
            if ctx.sandbox_stacks and not keep:
                ctx.teardown_notes += teardown_sandbox(
                    lambda cmd, t: sandbox.execute(cmd, timeout=t), ctx
                )
            elif ctx.sandbox_stacks:
                ctx.teardown_notes.append(
                    "sandbox stack kept (--keep); the cleanup job deletes it when it expires"
                )


def _graph_tools(settings: Settings, stack: ExitStack, notes: list[str]) -> list[BaseTool]:
    if settings.neo4j_password is None:
        notes.append("estate graph off: OPSAGENT_NEO4J_PASSWORD is not set")
        return []
    driver = open_driver(settings)
    stack.callback(driver.close)
    embedder = FoundryEmbedder(settings) if settings.foundry_endpoint else None
    if embedder is None:
        notes.append("similar_episodes off: OPSAGENT_FOUNDRY_ENDPOINT is not set")
    return make_graph_tools(Neo4jGraph(driver), embedder)


def _azure_tools(settings: Settings, notes: list[str]) -> list[BaseTool]:
    if not settings.subscription_id:
        notes.append("Azure tools off: AZURE_SUBSCRIPTION_ID is not set")
        return []

    cred = credential()
    rg = ResourceGraph(cred, settings.subscription_id)
    arm_get, arm_post = arm_client(
        lambda: cred.get_token("https://management.azure.com/.default").token
    )
    health = make_health_tools(arm_get, arm_post, settings.subscription_id)
    workspace = settings.log_analytics_workspace_id
    if not workspace:
        notes.append("log_query off: OPSAGENT_LOG_ANALYTICS_WORKSPACE_ID is not set")
        return make_azure_tools(rg.query) + health
    logs_client = LogsQueryClient(cred)

    def logs(query: str, span: timedelta, target: str | None) -> list[dict[str, Any]]:
        result = logs_client.query_workspace(target or workspace, query, timespan=span)
        tables = result.tables if result.status == LogsQueryStatus.SUCCESS else []
        rows: list[dict[str, Any]] = []
        for table in cast(list[Any], tables):
            cols = [str(c) for c in table.columns]
            rows.extend(dict(zip(cols, row, strict=False)) for row in table.rows)
        return rows

    return make_azure_tools(rg.query, logs) + health


def _bicep_mcp_tools(
    settings: Settings, change: ChangeSession, stack: ExitStack, notes: list[str]
) -> list[BaseTool]:
    """The Bicep MCP server in the run's sandbox. A run goes on without it (bicep_validate
    still checks every change), e.g. with a sandbox image built before it was added."""
    if not settings.bicep_mcp:
        notes.append("Bicep MCP server off: OPSAGENT_BICEP_MCP is false")
        return []
    client = bicep_mcp_client(change.sandbox.stdio_command(BICEP_MCP_SERVER))
    try:
        client.start()
    except McpError as exc:
        log.warning("%s", exc)
        notes.append("Bicep MCP server off: it did not start (rebuild the sandbox image)")
        return []
    stack.callback(client.stop)
    return make_bicep_mcp_tools(client)


def _start_mcp(
    client: McpStdioClient, name: str, stack: ExitStack, notes: list[str], hint: str
) -> bool:
    try:
        client.start()
    except McpError as exc:
        log.warning("%s", exc)
        notes.append(f"{name} off: it did not start ({hint})")
        return False
    stack.callback(client.stop)
    return True


def _design_mcp_tools(
    settings: Settings, change: ChangeSession, stack: ExitStack, notes: list[str]
) -> list[BaseTool]:
    """Design guidance for a design run: the Azure MCP Server in the run's sandbox and the
    Microsoft Learn MCP server. A run goes on without either (the design policy still
    checks the result), with a note."""
    tools: list[BaseTool] = []
    if not settings.azure_mcp:
        notes.append("Azure MCP Server off: OPSAGENT_AZURE_MCP is false")
    else:
        client = azure_mcp_client(change.sandbox.stdio_command(AZURE_MCP_SERVER))
        if _start_mcp(client, "Azure MCP Server", stack, notes, "rebuild the sandbox image"):
            tools += make_azure_mcp_tools(client)
    if not settings.learn_mcp_url:
        notes.append("Microsoft Learn MCP off: OPSAGENT_LEARN_MCP_URL is empty")
    else:
        client = learn_mcp(settings.learn_mcp_url)
        if _start_mcp(client, "Microsoft Learn MCP", stack, notes, "no network to Learn?"):
            tools += make_learn_mcp_tools(client)
    return tools


@contextmanager
def open_runtime(
    settings: Settings, repo_root: Path | None = None, change: ChangeSession | None = None
) -> Generator[AgentRuntime]:
    """Build the agent and close its connections on exit. With ``change``, the agent works
    in that run's sandbox and holds the change tools."""
    root = repo_root or Path.cwd()
    notes: list[str] = []
    kind = "qa" if change is None else "design" if change.ctx.design else "change"
    # Refuses before anything starts when the month's model spend is at its cap.
    meter, ledger = open_meter(settings.budgets, kind, root)
    with ExitStack() as stack:
        # Refuses while the agent is paused (opsagent pause).
        state = open_state(settings, root, stack)
        notes += state.notes
        tools = _graph_tools(settings, stack, notes) + _azure_tools(settings, notes)
        if state.wakeups is not None:
            tools.append(make_wakeup_tool(open_scheduler(settings, state.wakeups)))
        if change is not None:
            sandbox = change.sandbox

            def run_in_sandbox(cmd: str, timeout: int) -> ExecuteResponse:
                return sandbox.execute(cmd, timeout=timeout)

            if change.ctx.design:
                tools += make_design_tools(run_in_sandbox, change.ctx)
                tools += _design_mcp_tools(settings, change, stack, notes)
            else:
                tools += make_change_tools(run_in_sandbox, change.ctx)
            # AVM catalog and best practices help a design too (module names, versions).
            tools += _bicep_mcp_tools(settings, change, stack, notes)
        else:
            notes.append("read-only run: no sandbox or change tools (use opsagent change)")
        config = load_agent_config(root / settings.agent_config_dir)
        authz = OpaAuthzMiddleware.from_url(str(settings.opa_url), requester=settings.requester)
        graph = create_orchestrator(
            config,
            settings,
            model_for=foundry_model_factory(settings),
            tools=tools,
            tool_registry={t.name: t for t in tools},
            checkpointer=state.checkpointer,
            store=state.store,
            middleware=[
                PauseMiddleware(state.pause),
                TokenBudgetMiddleware(meter),
                *([LessonMiddleware(state.lessons, kind)] if state.lessons is not None else []),
                authz,
            ],
            backend=change.sandbox if change is not None else None,
            skills=[SKILLS] if change is not None else None,
        )
        tracer = make_tracer(settings)
        try:
            yield AgentRuntime(
                graph=graph,
                tracer=tracer,
                tools=tools,
                notes=notes,
                change=change,
                meter=meter,
                state=state,
            )
        finally:
            ledger.record(meter)
            flush = getattr(tracer, "flush", None)
            if callable(flush):
                flush()
