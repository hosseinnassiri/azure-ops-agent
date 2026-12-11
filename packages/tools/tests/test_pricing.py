"""azure_retail_prices: the public Retail Prices API, called directly (no network here)."""

import json
from collections.abc import Mapping
from typing import Any

import httpx

from opsagent_tools.pricing import PRICES_URL, make_pricing_tool, price_filter

ITEM = {
    "productName": "Azure Database for PostgreSQL Flexible Server Burstable BS Series Compute",
    "skuName": "B1ms",
    "armSkuName": "Standard_B1ms",
    "meterName": "B1MS vCore",
    "retailPrice": 0.0185,
    "unitOfMeasure": "1 Hour",
    "tierMinimumUnits": 0.0,
}


def test_filter_is_exact_and_quoted():
    f = price_filter("Azure Database for PostgreSQL", "Standard_B1ms", "CanadaCentral", "vCore")
    assert f == (
        "armRegionName eq 'canadacentral' and priceType eq 'Consumption' and "
        "serviceName eq 'Azure Database for PostgreSQL' and armSkuName eq 'Standard_B1ms' and "
        "contains(meterName, 'vCore')"
    )
    assert "O''Brien" in price_filter("O'Brien", "", "canadacentral")


def test_prices_are_compact_and_cached():
    calls: list[tuple[str, Mapping[str, str]]] = []

    def get(url: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        calls.append((url, params))
        return {"Items": [ITEM] * 30, "NextPageLink": None}

    tool = make_pricing_tool(get)
    args = {"service_name": "Azure Database for PostgreSQL", "sku_name": "Standard_B1ms"}
    out = json.loads(tool.invoke(args))
    assert out["count"] == 30
    assert out["truncated"] is True
    assert len(out["prices"]) == 25
    assert out["prices"][0] == {
        "product": ITEM["productName"],
        "sku": "B1ms",
        "arm_sku": "Standard_B1ms",
        "meter": "B1MS vCore",
        "unit_price": 0.0185,
        "unit": "1 Hour",
        "tier_min": 0.0,
    }
    tool.invoke(args)
    assert len(calls) == 1
    assert calls[0][0] == PRICES_URL
    assert calls[0][1]["currencyCode"] == "USD"


def test_errors_and_empty_answers_reach_the_model():
    def down(url: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        raise httpx.ConnectTimeout("timed out", request=httpx.Request("GET", url))

    out = json.loads(make_pricing_tool(down).invoke({"service_name": "Key Vault"}))
    assert "retail prices API" in out["error"]

    empty = make_pricing_tool(lambda url, params: {"Items": []})
    assert "check service_name" in json.loads(empty.invoke({"service_name": "Nope"}))["hint"]
