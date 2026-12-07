import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from langchain_core.tools import ToolException
from mcp import types

from opsagent_tools.bicep_mcp import (
    BICEP_MCP_TOOLS,
    SERVER,
    McpError,
    McpStdioClient,
    make_bicep_mcp_tools,
    render_result,
    sandbox_bicep_mcp,
    workspace_path,
)

FAKE = Path(__file__).parent / "fixtures" / "fake_bicep_mcp.py"


@pytest.fixture(scope="module")
def client() -> Iterator[McpStdioClient]:
    with McpStdioClient(sys.executable, [str(FAKE)], start_timeout=60) as c:
        yield c


def _tools(client: McpStdioClient):
    return {t.name: t for t in make_bicep_mcp_tools(client)}


def test_only_allowed_tools_are_exposed(client: McpStdioClient):
    tools = _tools(client)
    assert set(tools) == {
        "get_bicep_best_practices",
        "get_file_references",
        "get_deployment_snapshot",
    }
    assert client.instructions == "call get_bicep_best_practices first"


def test_single_text_field_comes_back_as_plain_text(client: McpStdioClient):
    out = _tools(client)["get_bicep_best_practices"].invoke({})
    assert out == "# Bicep best practices\n- Use AVM modules."


def test_relative_paths_resolve_under_workspace(client: McpStdioClient):
    out = _tools(client)["get_file_references"].invoke({"filePath": "workloads/pilot/main.bicep"})
    assert out == (
        '{"fileUris":["/workspace/workloads/pilot/main.bicep","/workspace/modules/a.bicep"]}'
    )


def test_paths_outside_workspace_are_refused_before_the_call(client: McpStdioClient):
    tool = _tools(client)["get_deployment_snapshot"]
    for bad in ("/run/secrets/azure.pem", "/workspace/../run/secrets/azure.pem", "../x"):
        out = tool.invoke({"filePath": bad})
        assert "outside /workspace" in out


def test_server_errors_reach_the_model(client: McpStdioClient):
    out = _tools(client)["get_deployment_snapshot"].invoke({"filePath": "/workspace/nope.bicep"})
    assert "file not found" in out


def test_workspace_path():
    assert workspace_path("main.bicep") == "/workspace/main.bicep"
    assert workspace_path(" /workspace/a/b.bicepparam ") == "/workspace/a/b.bicepparam"
    with pytest.raises(ToolException):
        workspace_path("/etc/passwd")
    with pytest.raises(ToolException):
        workspace_path("/workspaces/x")


def test_render_result_falls_back_to_text_blocks():
    result = types.CallToolResult(content=[types.TextContent(type="text", text="hi")])
    assert render_result(result) == "hi"


def test_server_that_does_not_start_raises():
    with pytest.raises(McpError):
        McpStdioClient(sys.executable, ["-c", "import sys; sys.exit(3)"], start_timeout=30).start()


def test_sandbox_command_runs_the_server_in_the_container():
    c = sandbox_bicep_mcp("opsagent-sbx-r1")
    assert c.command == "docker"
    assert list(c.args) == ["exec", "-i", "--workdir", "/workspace", "opsagent-sbx-r1", SERVER]


def test_allow_list_has_no_build_or_decompile_tools():
    assert not {t for t in BICEP_MCP_TOOLS if t.startswith(("build_", "decompile_", "format_"))}
