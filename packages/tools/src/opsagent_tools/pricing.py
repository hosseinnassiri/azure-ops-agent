"""``azure_retail_prices`` for design runs (M6): the public Azure Retail Prices API, called
from the agent's process.

The Azure MCP Server's pricing tool was the slow part of the first design eval (9 calls, one
timed out after 90 s, the run took 36 minutes). The API itself answers an exact filter in
about a second, so this calls it directly: one page, an exact filter, a short timeout, and
an in-process cache so the same question is never asked twice in a run. One call takes
the queries for every component (the evals still made 12 to 31 calls, one model turn
each). No sign-in; the
API is public and reads nothing from the subscription.
"""

import json
from collections.abc import Callable, Mapping
from typing import Any, cast

import httpx
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

PRICES_URL = "https://prices.azure.com/api/retail/prices"
TIMEOUT = 20.0
MAX_ITEMS = 25
MAX_QUERIES = 12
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


class PriceQuery(BaseModel):
    service_name: str = Field(
        description='serviceName, e.g. "Azure Database for PostgreSQL", "Azure Container Apps", '
        '"Key Vault", "Log Analytics", "Storage", "Azure Monitor"'
    )
    sku_name: str = Field("", description='exact ARM SKU (armSkuName), e.g. "Standard_B1ms"')
    meter_contains: str = Field("", description='a word of the meter name, e.g. "vCPU"')
    region: str = DEFAULT_REGION


def _rows(items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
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


def make_pricing_tool(get: Get = _http_get) -> BaseTool:
    cache: dict[str, dict[str, Any]] = {}

    def one(q: PriceQuery) -> dict[str, Any]:
        flt = price_filter(q.service_name, q.sku_name, q.region, q.meter_contains)
        if flt in cache:
            return cache[flt]
        try:
            data = get(PRICES_URL, {"$filter": flt, "currencyCode": "USD"})
        except (httpx.HTTPError, ValueError) as exc:
            return {"filter": flt, "error": f"retail prices API: {exc}"}
        items = cast(list[Mapping[str, Any]], data.get("Items") or [])
        rows = _rows(items)
        out: dict[str, Any] = {
            "filter": flt,
            "count": len(items),
            "truncated": len(items) > MAX_ITEMS or bool(data.get("NextPageLink")),
            "prices": rows,
        }
        if not rows:
            out["hint"] = "no prices: check service_name and the exact ARM SKU"
        cache[flt] = out
        return out

    def azure_retail_prices(queries: list[PriceQuery]) -> str:
        """Retail prices (USD, pay as you go) from the public Azure Retail Prices API, for
        several services in one call: pass one query per component (at most 12), each with
        the service name and the exact ARM SKU, or a meter word for services priced by meter.
        Returns, per query, at most 25 prices: product, sku, meter, unit price, unit of
        measure and tier minimum. Price every component in one call; repeats are cached.
        """
        if len(queries) > MAX_QUERIES:
            return json.dumps({"error": f"at most {MAX_QUERIES} queries in one call"})
        return json.dumps([one(q) for q in queries])

    return StructuredTool.from_function(azure_retail_prices)
