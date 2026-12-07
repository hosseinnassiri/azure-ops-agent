"""Agent tools: large-output offload, graph and Azure reads, and the change flow (code
sandbox, Bicep MCP server, validate, what-if, sandbox deploy, pull request)."""

from opsagent_tools.azure import make_azure_tools
from opsagent_tools.bicep_mcp import (
    BICEP_MCP_TOOLS,
    McpError,
    McpStdioClient,
    make_bicep_mcp_tools,
    sandbox_bicep_mcp,
)
from opsagent_tools.change import (
    ChangeContext,
    make_change_tools,
    preview_only_change,
    render_pr_body,
    teardown_sandbox,
)
from opsagent_tools.graph import impact_of, make_graph_tools, similar_episodes
from opsagent_tools.offload import OffloadResult, estimate_tokens, offload_if_large
from opsagent_tools.sandbox import DockerSandbox, SandboxError, SandboxSpec
from opsagent_tools.workspace import ChangeWorkspace, WorkspaceError

__all__ = [
    "BICEP_MCP_TOOLS",
    "ChangeContext",
    "ChangeWorkspace",
    "DockerSandbox",
    "McpError",
    "McpStdioClient",
    "OffloadResult",
    "SandboxError",
    "SandboxSpec",
    "WorkspaceError",
    "estimate_tokens",
    "impact_of",
    "make_azure_tools",
    "make_bicep_mcp_tools",
    "make_change_tools",
    "make_graph_tools",
    "offload_if_large",
    "preview_only_change",
    "render_pr_body",
    "sandbox_bicep_mcp",
    "similar_episodes",
    "teardown_sandbox",
]
