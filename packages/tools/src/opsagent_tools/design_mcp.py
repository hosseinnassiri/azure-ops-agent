"""MCP tools for design runs (M6): Azure Well-Architected and pricing guidance, and the
Microsoft Learn docs (Architecture Center).

- The Azure MCP Server (NuGet ``Azure.Mcp.linux-x64``) runs in the run's sandbox
  (``local/sandbox/bin/azure-mcp``), started with only three read-only tools, none of which
  reads the subscription: WAF service guides, Cloud Architect (requirement questions and a
  WAF-aligned recommendation; stateless) and retail prices (the public prices API).
- The Microsoft Learn MCP server is remote (streamable HTTP, no sign-in): docs search and
  fetch, for Architecture Center reference architectures and service limits.

The agent sees stable names (``waf_service_guide``, ``cloud_architect_design``,
``azure_retail_prices``, ``learn_docs_search``, ``learn_docs_fetch``), so a server renaming
its tools changes this file, not the prompts or the OPA allow list. Azure MCP Server names
its tools with or without the ``azmcp_`` prefix depending on the version; both are matched.
"""

from langchain_core.tools import BaseTool

from opsagent_tools.bicep_mcp import WORKSPACE, McpStdioClient, make_mcp_tools

AZURE_MCP_SERVER = "/opt/opsagent/bin/azure-mcp"
LEARN_MCP_URL = "https://learn.microsoft.com/api/mcp"

_AZURE = {
    "wellarchitectedframework_serviceguide_get": "waf_service_guide",
    "cloudarchitect_design": "cloud_architect_design",
    "pricing_get": "azure_retail_prices",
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


# A retail price query with loose filters can page through thousands of meters (180 s in the
# first live run). 60 s was too short for one exact-SKU query in the third, so 90 s, and the
# prompt says to narrow the filter and retry once on a timeout.
AZURE_MCP_CALL_TIMEOUT = 90


def sandbox_azure_mcp(container: str, docker: str = "docker") -> McpStdioClient:
    """The Azure MCP Server (design tools only) inside a run's sandbox container."""
    return McpStdioClient(
        command=docker,
        args=["exec", "-i", "--workdir", WORKSPACE, container, AZURE_MCP_SERVER],
        call_timeout=AZURE_MCP_CALL_TIMEOUT,
    )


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
