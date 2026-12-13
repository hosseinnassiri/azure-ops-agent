"""MCP tools for design runs (M6): Azure Well-Architected and pricing guidance, and the
Microsoft Learn docs (Architecture Center).

- The Azure MCP Server (NuGet ``Azure.Mcp.linux-x64``) runs in the run's sandbox
  (``local/sandbox/bin/azure-mcp``), started with only two read-only tools, none of which
  reads the subscription: WAF service guides and Cloud Architect (requirement questions and a
  WAF-aligned recommendation; stateless). Retail prices are ``opsagent_tools.pricing`` (the
  public API called directly: the server's pricing tool took up to 90 s a call).
- The Microsoft Learn MCP server is remote (streamable HTTP, no sign-in): docs search and
  fetch, for Architecture Center reference architectures and service limits.

The agent sees stable names (``waf_service_guide``, ``cloud_architect_design``,
``learn_docs_search``, ``learn_docs_fetch``), so a server renaming
its tools changes this file, not the prompts or the OPA allow list. Azure MCP Server names
its tools with or without the ``azmcp_`` prefix depending on the version; both are matched.
"""

from collections.abc import Sequence

from langchain_core.tools import BaseTool

from opsagent_tools.bicep_mcp import WORKSPACE, McpStdioClient, make_mcp_tools

AZURE_MCP_SERVER = "/opt/opsagent/bin/azure-mcp"
LEARN_MCP_URL = "https://learn.microsoft.com/api/mcp"

_AZURE = {
    "wellarchitectedframework_serviceguide_get": "waf_service_guide",
    "cloudarchitect_design": "cloud_architect_design",
}
AZURE_MCP_TOOLS: dict[str, str] = {**_AZURE, **{f"azmcp_{k}": v for k, v in _AZURE.items()}}
"""Server tool name -> name the agent sees."""

LEARN_MCP_TOOLS: dict[str, str] = {
    "microsoft_docs_search": "learn_docs_search",
    "microsoft_docs_fetch": "learn_docs_fetch",
}

DESIGN_MCP_TOOL_NAMES = frozenset({*_AZURE.values(), *LEARN_MCP_TOOLS.values()})

# A fetched Learn page can be long; the architect needs the reference architecture's
# components and considerations, not the whole page.
LEARN_MAX_CHARS = 30_000
AZURE_MAX_CHARS = 40_000


# The server's pricing tool needed 90 s (it is no longer exposed); WAF guides and Cloud
# Architect answer in seconds, but keep the margin for a cold start of the server.
AZURE_MCP_CALL_TIMEOUT = 90


def sandbox_azure_mcp(container: str, docker: str = "docker") -> McpStdioClient:
    """The Azure MCP Server (design tools only) inside a run's sandbox container."""
    return azure_mcp_client(
        [docker, "exec", "-i", "--workdir", WORKSPACE, container, AZURE_MCP_SERVER]
    )


def azure_mcp_client(argv: Sequence[str]) -> McpStdioClient:
    """The Azure MCP Server started by ``argv`` (a sandbox's ``stdio_command(...)``)."""
    return McpStdioClient(command=argv[0], args=list(argv[1:]), call_timeout=AZURE_MCP_CALL_TIMEOUT)


def learn_mcp(url: str = LEARN_MCP_URL) -> McpStdioClient:
    """The remote Microsoft Learn MCP server."""
    return McpStdioClient(command=url, start_timeout=60, call_timeout=60)


def make_azure_mcp_tools(client: McpStdioClient) -> list[BaseTool]:
    return make_mcp_tools(
        client, AZURE_MCP_TOOLS, server="Azure MCP Server", max_chars=AZURE_MAX_CHARS
    )


def make_learn_mcp_tools(client: McpStdioClient) -> list[BaseTool]:
    return make_mcp_tools(
        client, LEARN_MCP_TOOLS, server="Microsoft Learn MCP server", max_chars=LEARN_MAX_CHARS
    )
