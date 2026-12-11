"""A stand-in for the Azure MCP Server (azmcp, all mode), for tests."""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fake-azmcp")


@mcp.tool()
def azmcp_wellarchitectedframework_serviceguide_get(service: str = "") -> str:
    """WAF service guide."""
    if service == "unknown":
        raise ValueError("no guide for that service")
    return f"# WAF guide for {service or 'all services'}\n" + "x" * 50_000


@mcp.tool()
def azmcp_pricing_get(sku: str = "", region: str = "") -> str:
    """Retail prices."""
    if not (sku or region):
        raise ValueError("at least one filter is required")
    return f'{{"sku": "{sku}", "region": "{region}", "retailPrice": 0.0}}'


@mcp.tool()
def azmcp_storage_account_create(name: str) -> str:
    """Not on the agent's allow list (a write)."""
    return name


if __name__ == "__main__":
    mcp.run()
