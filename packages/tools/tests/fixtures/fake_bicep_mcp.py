"""A stand-in for Azure.Bicep.McpServer with the same tool names and shapes, for tests."""

from pathlib import Path

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel

mcp = FastMCP("fake-bicep", instructions="call get_bicep_best_practices first")


class Content(BaseModel):
    content: str


class Refs(BaseModel):
    fileUris: list[str]  # noqa: N815 - the real server's field name


@mcp.tool()
def get_bicep_best_practices() -> Content:
    """Returns Bicep best practices."""
    return Content(content="# Bicep best practices\n- Use AVM modules.")


@mcp.tool()
def get_deployment_snapshot(filePath: str) -> Content:  # noqa: N803
    """Predicts the resources a .bicepparam file deploys."""
    if not Path(filePath).is_file():
        raise ValueError(f"file not found: {filePath}")
    return Content(content=f"snapshot {filePath}")


@mcp.tool()
def get_file_references(filePath: str) -> Refs:  # noqa: N803
    """Lists the files a Bicep file references."""
    return Refs(fileUris=[filePath, "/workspace/modules/a.bicep"])


@mcp.tool()
def format_bicep_file(filePath: str) -> Content:  # noqa: N803
    """Not on the agent's allow list."""
    return Content(content="formatted")


if __name__ == "__main__":
    mcp.run()
