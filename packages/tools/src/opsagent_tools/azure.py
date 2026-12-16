"""Read-only Azure tools: Resource Graph and Log Analytics (KQL).

They take plain callables, so tests need no Azure and the caller chooses the identity
(locally sp-opsagent-local, which is Reader on the subscription).
"""

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

MAX_ROWS = 200

KqlRunner = Callable[[str], list[dict[str, Any]]]
LogRunner = Callable[[str, timedelta, str | None], list[dict[str, Any]]]
"""(query, timespan, workspace customer ID or None for the agent's own workspace)"""


def _rows(rows: list[dict[str, Any]]) -> str:
    out: dict[str, Any] = {"rows": rows[:MAX_ROWS], "count": len(rows)}
    if len(rows) > MAX_ROWS:
        out["truncated"] = f"showing {MAX_ROWS} of {len(rows)} rows; narrow the query"
    return json.dumps(out, default=str)


def make_azure_tools(
    resource_graph: KqlRunner | None, logs: LogRunner | None = None
) -> list[BaseTool]:
    tools: list[BaseTool] = []
    if resource_graph is not None:
        run_rg = resource_graph

        def resource_graph_query(query: str) -> str:
            """Run a read-only Azure Resource Graph KQL query over the subscription.

            Tables: resources, resourcecontainers, policyresources, healthresources.
            Project only the columns you need; at most 200 rows come back.
            """
            return _rows(run_rg(query))

        tools.append(StructuredTool.from_function(resource_graph_query))
    if logs is not None:
        run_logs = logs

        def log_query(query: str, hours: int = 24, workspace_id: str = "") -> str:
            """Run a KQL query on a Log Analytics workspace over the last ``hours`` (1 to
            168). Default: the agent's own workspace. A workload's app logs
            (ContainerAppConsoleLogs, ContainerAppSystemLogs; columns Log, ContainerAppName,
            RevisionName, no _s suffixes; a job's rows name it in JobName instead) are in its
            own workspace
            log-<workload>-<env>: pass its customer ID (Resource Graph:
            resources | where type =~ 'microsoft.operationalinsights/workspaces' | project
            name, properties.customerId)."""
            span = timedelta(hours=max(1, min(hours, 168)))
            return _rows(run_logs(query, span, workspace_id.strip() or None))

        tools.append(StructuredTool.from_function(log_query))
    return tools
