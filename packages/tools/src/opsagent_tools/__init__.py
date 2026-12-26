"""Agent tools: large-output offload, graph and Azure reads, and the change flow (code
sandbox, Bicep MCP server, validate, what-if, sandbox deploy, pull request)."""

from opsagent_tools.azure import make_azure_tools
from opsagent_tools.bicep_mcp import (
    BICEP_MCP_TOOLS,
    McpError,
    McpStdioClient,
    bicep_mcp_client,
    make_bicep_mcp_tools,
    sandbox_bicep_mcp,
)
from opsagent_tools.bicep_mcp import (
    SERVER as BICEP_MCP_SERVER,
)
from opsagent_tools.change import (
    ChangeContext,
    make_change_tools,
    preview_only_change,
    render_pr_body,
    teardown_sandbox,
)
from opsagent_tools.design import make_design_tools, render_design_pr_body
from opsagent_tools.design_mcp import (
    AZURE_MCP_SERVER,
    DESIGN_MCP_TOOL_NAMES,
    azure_mcp_client,
    learn_mcp,
    make_azure_mcp_tools,
    make_learn_mcp_tools,
    sandbox_azure_mcp,
)
from opsagent_tools.graph import impact_of, make_graph_tools, similar_episodes
from opsagent_tools.health import arm_client, make_health_tools, read_health_state
from opsagent_tools.offload import OffloadResult, estimate_tokens, offload_if_large
from opsagent_tools.sandbox import (
    DockerSandbox,
    LocalPaths,
    LocalSandbox,
    Sandbox,
    SandboxError,
    SandboxSpec,
)
from opsagent_tools.wakeup import WakeupRequest, make_wakeup_tool
from opsagent_tools.workspace import ChangeWorkspace, WorkspaceError

__all__ = [
    "AZURE_MCP_SERVER",
    "BICEP_MCP_SERVER",
    "BICEP_MCP_TOOLS",
    "DESIGN_MCP_TOOL_NAMES",
    "ChangeContext",
    "ChangeWorkspace",
    "DockerSandbox",
    "LocalPaths",
    "LocalSandbox",
    "McpError",
    "McpStdioClient",
    "OffloadResult",
    "Sandbox",
    "SandboxError",
    "SandboxSpec",
    "WakeupRequest",
    "WorkspaceError",
    "arm_client",
    "azure_mcp_client",
    "bicep_mcp_client",
    "estimate_tokens",
    "impact_of",
    "learn_mcp",
    "make_azure_mcp_tools",
    "make_azure_tools",
    "make_bicep_mcp_tools",
    "make_change_tools",
    "make_design_tools",
    "make_graph_tools",
    "make_health_tools",
    "make_learn_mcp_tools",
    "make_wakeup_tool",
    "offload_if_large",
    "preview_only_change",
    "read_health_state",
    "render_design_pr_body",
    "render_pr_body",
    "sandbox_azure_mcp",
    "sandbox_bicep_mcp",
    "similar_episodes",
    "teardown_sandbox",
]
