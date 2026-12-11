"""``azure_retail_prices`` for design runs (M6): the public Azure Retail Prices API, called
from the agent's process.

The Azure MCP Server's pricing tool was the slow part of the first design eval (9 calls, one
timed out after 90 s, the run took 36 minutes). The API itself answers an exact filter in
about a second, so this calls it directly: one page, an exact filter, a short timeout, and
an in-process cache so the same question is never asked twice in a run. No sign-in; the
API is public and reads nothing from the subscription.
"""

import json
from collections.abc import Callable, Mapping
from typing import Any, cast

import httpx
from langchain_core.tools import BaseTool, StructuredTool

PRICES_URL = "https://prices.azure.com/api/retail/prices"
TIMEOUT = 20.0
MAX_ITEMS = 25
DEFAULT_REGION = "canadacentral"

Get = Callable[[str, Mapping[str, str]], Mapping[str, Any]]


def _http_get(url: str, params: Mapping[str, str]) -> Mapping[str, Any]:
    resp = httpx.get(url, params=dict(params), timeout=TIMEOUT)
    resp.raise_for_status()
    return cast(Mapping[str, Any], resp.json())


def _quote(value: str) -> str:
    return value.replace("'", "''")


def price_filter(service_name: str, sku_name: str, region: str, meter_contains: str = "") -> str:
    parts = [f"armRegionName eq '{_quote(region.lower())}'", "priceType eq 'Consumption'"]
    if service_name:
        parts.append(f"serviceName eq '{_quote(service_name)}'")
    if sku_name:
        parts.append(f"armSkuName eq '{_quote(sku_name)}'")
    if meter_contains:
        parts.append(f"contains(meterName, '{_quote(meter_contains)}')")
    return " and ".join(parts)


def make_pricing_tool(get: Get = _http_get) -> BaseTool:
    cache: dict[str, str] = {}

    def azure_retail_prices(
        service_name: str,
        sku_name: str = "",
        meter_contains: str = "",
        region: str = DEFAULT_REGION,
    ) -> str:
        """Retail prices (USD, pay as you go) from the public Azure Retail Prices API.

        ``service_name`` is the API's serviceName, e.g. "Azure Database for PostgreSQL",
        "Azure Container Apps", "Key Vault", "Log Analytics", "Storage", "Azure Monitor".
        ``sku_name`` is the exact ARM SKU (armSkuName, e.g. "Standard_B1ms"); leave it empty
        for services priced by meter, and narrow with ``meter_contains`` (e.g. "vCPU",
        "Storage", "Operations"). Returns at most 25 prices: product, sku, meter, unit price,
        unit of measure and tier minimum. Ask once per component; the answer is cached.
        """
        flt = price_filter(service_name, sku_name, region, meter_contains)
        if flt in cache:
            return cache[flt]
        try:
            data = get(PRICES_URL, {"$filter": flt, "currencyCode": "USD"})
        except (httpx.HTTPError, ValueError) as exc:
            return json.dumps({"error": f"retail prices API: {exc}", "filter": flt})
        items = cast(list[Mapping[str, Any]], data.get("Items") or [])
        rows = [
            {
                "product": i.get("productName"),
                "sku": i.get("skuName"),
                "arm_sku": i.get("armSkuName"),
                "meter": i.get("meterName"),
                "unit_price": i.get("retailPrice"),
                "unit": i.get("unitOfMeasure"),
                "tier_min": i.get("tierMinimumUnits"),
            }
            for i in items[:MAX_ITEMS]
        ]
        out = json.dumps(
            {
                "filter": flt,
                "count": len(items),
                "truncated": len(items) > MAX_ITEMS or bool(data.get("NextPageLink")),
                "prices": rows,
                "hint": "" if rows else "no prices: check service_name and the exact ARM SKU",
            }
        )
        cache[flt] = out
        return out

    return StructuredTool.from_function(azure_retail_prices)
