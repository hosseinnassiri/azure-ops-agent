"""Wires the local-first agent: Foundry models, OPA middleware, Postgres checkpointer and
store, the estate graph (Neo4j), read-only Azure tools and tracing.

Pieces that are not configured yet are left out with a note, so the agent still starts
(for example before stk-opsagent exists there is no Log Analytics workspace).
"""

import logging
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from azure.monitor.query import LogsQueryClient, LogsQueryStatus
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres import PostgresStore
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from opsagent_agent.authz import OpaAuthzMiddleware
from opsagent_agent.config import load_agent_config
from opsagent_agent.models import FoundryEmbedder, foundry_model_factory
from opsagent_agent.orchestrator import create_orchestrator
from opsagent_agent.tracing import make_tracer
from opsagent_core import Settings
from opsagent_core.interfaces import Tracer
from opsagent_graph.store import Neo4jGraph, open_driver
from opsagent_graph.sync.azure import ResourceGraph, credential
from opsagent_tools import make_azure_tools, make_graph_tools

log = logging.getLogger(__name__)


@dataclass
class AgentRuntime:
    graph: Any
    tracer: Tracer
    tools: list[BaseTool]
    notes: list[str] = field(default_factory=list[str])


def _postgres(settings: Settings, stack: ExitStack) -> tuple[Any, Any]:
    if settings.postgres_uri is None:
        return InMemorySaver(), InMemoryStore()
    pool = stack.enter_context(
        ConnectionPool(
            settings.postgres_uri.get_secret_value(),
            max_size=8,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "connect_timeout": 5,
            },
            timeout=15,
        )
    )
    saver = PostgresSaver(cast(Any, pool))
    store = PostgresStore(cast(Any, pool))
    saver.setup()
    store.setup()
    return saver, store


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
    workspace = settings.log_analytics_workspace_id
    if not workspace:
        notes.append("log_query off: OPSAGENT_LOG_ANALYTICS_WORKSPACE_ID is not set")
        return make_azure_tools(rg.query)
    logs_client = LogsQueryClient(cred)

    def logs(query: str, span: timedelta) -> list[dict[str, Any]]:
        result = logs_client.query_workspace(workspace, query, timespan=span)
        tables = result.tables if result.status == LogsQueryStatus.SUCCESS else []
        rows: list[dict[str, Any]] = []
        for table in cast(list[Any], tables):
            cols = [str(c) for c in table.columns]
            rows.extend(dict(zip(cols, row, strict=False)) for row in table.rows)
        return rows

    return make_azure_tools(rg.query, logs)


@contextmanager
def open_runtime(settings: Settings, repo_root: Path | None = None) -> Generator[AgentRuntime]:
    """Build the agent and close its connections on exit."""
    root = repo_root or Path.cwd()
    notes: list[str] = []
    with ExitStack() as stack:
        checkpointer, store = _postgres(settings, stack)
        if settings.postgres_uri is None:
            notes.append("runs are kept in memory: OPSAGENT_POSTGRES_URI is not set")
        tools = _graph_tools(settings, stack, notes) + _azure_tools(settings, notes)
        config = load_agent_config(root / settings.agent_config_dir)
        authz = OpaAuthzMiddleware.from_url(str(settings.opa_url), requester=settings.requester)
        graph = create_orchestrator(
            config,
            settings,
            model_for=foundry_model_factory(settings),
            tools=tools,
            tool_registry={t.name: t for t in tools},
            checkpointer=checkpointer,
            store=store,
            middleware=[authz],
        )
        tracer = make_tracer(settings)
        try:
            yield AgentRuntime(graph=graph, tracer=tracer, tools=tools, notes=notes)
        finally:
            flush = getattr(tracer, "flush", None)
            if callable(flush):
                flush()
