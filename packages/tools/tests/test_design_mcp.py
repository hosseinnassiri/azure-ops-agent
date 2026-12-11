import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from opsagent_tools.bicep_mcp import McpStdioClient
from opsagent_tools.design_mcp import (
    AZURE_MAX_CHARS,
    AZURE_MCP_SERVER,
    DESIGN_MCP_TOOL_NAMES,
    learn_mcp,
    make_azure_mcp_tools,
    sandbox_azure_mcp,
)

FAKE = Path(__file__).parent / "fixtures" / "fake_azure_mcp.py"


@pytest.fixture(scope="module")
def client() -> Iterator[McpStdioClient]:
    with McpStdioClient(sys.executable, [str(FAKE)], start_timeout=60) as c:
        yield c


def test_stable_names_and_no_writes(client: McpStdioClient):
    tools = {t.name: t for t in make_azure_mcp_tools(client)}
    # cloud_architect_design is missing from the fake: logged, not fatal. The server's pricing
    # tool is not exposed (opsagent_tools.pricing replaces it).
    assert set(tools) == {"waf_service_guide"}
    assert set(tools) <= DESIGN_MCP_TOOL_NAMES


def test_long_results_are_cut(client: McpStdioClient):
    tools = {t.name: t for t in make_azure_mcp_tools(client)}
    out = tools["waf_service_guide"].invoke({"service": "Container Apps"})
    assert out.startswith("# WAF guide for Container Apps")
    assert out.endswith(f"[cut at {AZURE_MAX_CHARS} characters]")


def test_server_errors_reach_the_model(client: McpStdioClient):
    tools = {t.name: t for t in make_azure_mcp_tools(client)}
    assert "no guide" in tools["waf_service_guide"].invoke({"service": "unknown"})


def test_clients():
    sbx = sandbox_azure_mcp("opsagent-sbx-1")
    assert sbx.args[-1] == AZURE_MCP_SERVER
    assert sbx.call_timeout == 90
    assert not sbx.remote
    assert learn_mcp().remote
