import json
from collections.abc import Mapping
from typing import Any

import pytest

from opsagent_core.interfaces import Embedder, GraphReader
from opsagent_tools.graph import impact_of, make_graph_tools, similar_episodes

KV = "/subscriptions/s/resourcegroups/rg/providers/microsoft.keyvault/vaults/kv"
PE = "/subscriptions/s/resourcegroups/rg/providers/microsoft.network/privateendpoints/pe"
VNET = "/subscriptions/s/resourcegroups/rg/providers/microsoft.network/virtualnetworks/v"


class FakeReader:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], int]] = []

    def query(
        self, cypher: str, params: Mapping[str, Any] | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        p = dict(params or {})
        self.calls.append((cypher, p, limit))
        if "DELETE" in cypher:
            raise ValueError("read-only queries only")
        if "RETURN r.id AS id" in cypher:
            return [{"id": p["id"], "name": "kv"}] if p["id"] == KV else []
        if "DEPENDS_ON*1.." in cypher:
            return [
                {"direction": "depended_on_by", "from": PE, "to": KV, "via": "pls"},
                {"direction": "depended_on_by", "from": PE, "to": VNET, "via": "subnet"},
            ]
        if "WATCHES" in cypher:
            assert KV in p["ids"]
            return [
                {
                    "resource": KV,
                    "model": "hm-pilot-dev",
                    "entity": "key-vault",
                    "impact": "Limited",
                    "state": "Healthy",
                }
            ]
        if "queryNodes" in cypher:
            return [{"id": "e1", "summary": "fixed kv firewall", "score": 0.9, "lessons": ["x"]}]
        return [{"n": 1}]


class FakeEmbedder:
    def embed(self, text: str) -> list[float]:
        return [float(len(text)), 0.0]


def test_fakes_satisfy_protocols() -> None:
    assert isinstance(FakeReader(), GraphReader)
    assert isinstance(FakeEmbedder(), Embedder)


def test_impact_of_shapes_the_subgraph() -> None:
    out = impact_of(FakeReader(), KV.upper(), hops=2)
    assert out["resource"]["id"] == KV
    assert out["depended_on_by"] == [PE]
    assert out["depends_on"] == []
    assert set(out["nodes"]) == {KV, PE, VNET}
    assert out["health_entities"] == [
        {
            "resource": KV,
            "model": "hm-pilot-dev",
            "entity": "key-vault",
            "impact": "Limited",
            "state": "Healthy",
        }
    ]


def test_impact_of_validates_hops_and_unknown_resources() -> None:
    with pytest.raises(ValueError, match="hops"):
        impact_of(FakeReader(), KV, hops=4)
    assert impact_of(FakeReader(), "/nope")["resource"] is None


def test_impact_of_formats_hops_into_pattern() -> None:
    r = FakeReader()
    impact_of(r, KV, hops=3)
    assert any("DEPENDS_ON*1..3" in c for c, _, _ in r.calls)


def test_similar_episodes_embeds_and_caps_k() -> None:
    r = FakeReader()
    out = similar_episodes(r, FakeEmbedder(), "kv firewall", k=99)
    assert out[0]["id"] == "e1"
    _, params, limit = r.calls[-1]
    assert params["k"] == 20
    assert limit == 20
    assert params["vector"] == [11.0, 0.0]


def test_tools_are_named_and_return_json() -> None:
    tools = {t.name: t for t in make_graph_tools(FakeReader(), FakeEmbedder())}
    assert set(tools) == {"graph_query", "impact_of", "similar_episodes"}
    assert json.loads(tools["graph_query"].invoke({"cypher": "MATCH (n) RETURN 1 AS n"})) == [
        {"n": 1}
    ]
    assert tools["graph_query"].invoke({"cypher": "MATCH (n) DELETE n"}).startswith("error:")
    assert json.loads(tools["impact_of"].invoke({"resource_id": KV}))["depended_on_by"] == [PE]
    assert tools["impact_of"].invoke({"resource_id": KV, "hops": 9}).startswith("error:")
    assert json.loads(tools["similar_episodes"].invoke({"text": "x"}))[0]["id"] == "e1"


def test_similar_episodes_needs_an_embedder() -> None:
    assert [t.name for t in make_graph_tools(FakeReader())] == ["graph_query", "impact_of"]
