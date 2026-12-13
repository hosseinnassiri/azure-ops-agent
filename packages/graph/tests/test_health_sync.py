from typing import Any

from opsagent_graph.sync import health

HM = "/subscriptions/s/resourcegroups/rg-pilot-dev/providers/microsoft.cloudhealth/healthmodels/hm-pilot-dev"
CA = "/subscriptions/s/resourceGroups/rg-pilot-dev/providers/Microsoft.App/containerApps/ca-pilot-api"


def ent(name: str, state: str, rid: str = "", signals: int = 0, **props: Any) -> dict[str, Any]:
    p: dict[str, Any] = {"healthState": state, "displayName": name, **props}
    if rid:
        p["signalGroups"] = {"azureResource": {"azureResourceId": rid, "signals": [{}] * signals}}
    return {"name": name, "properties": p}


ENTITIES = [
    ent("hm-pilot-dev", "Degraded"),
    ent("api", "Healthy", CA, 2),
    ent("group", "Healthy"),  # generic entity: no resource, no edge
]
ROW = {
    "id": HM,
    "name": "hm-pilot-dev",
    "resourceGroup": "rg-pilot-dev",
    "tags": {"workload": "pilot", "environment": "dev"},
}


def test_model_node_part_of_environment_and_watches_resources() -> None:
    b = health.build_batch([{**ROW, "entities": ENTITIES}])
    node = b.nodes[("HealthModel", HM)]
    assert node.props["state"] == "Degraded"
    assert node.props["workload"] == "pilot"
    assert node.props["entities"] == 3
    (part,) = b.edges_of("PART_OF")
    assert (part.from_key, part.to_key) == (HM, "pilot/dev")
    (w,) = b.edges_of("WATCHES")
    assert w.to_key == CA.lower()
    assert w.props["entity"] == "api"
    assert w.props["impact"] == "Standard"
    assert w.props["metricSignals"] == 2


def test_fetch_reads_entities_and_survives_a_failing_model() -> None:
    calls: list[str] = []

    def query(kql: str) -> list[dict[str, Any]]:
        assert "microsoft.cloudhealth/healthmodels" in kql
        return [ROW, {**ROW, "id": HM + "x", "name": "hm-pilot-devx"}]

    def arm_get(path: str) -> dict[str, Any] | None:
        calls.append(path)
        if "devx" in path:
            raise RuntimeError("403")
        return {"value": ENTITIES}

    b = health.fetch(query, arm_get)
    assert calls[0] == f"{HM}/entities?api-version=2026-11-01"
    assert len([n for n in b.nodes if n[0] == "HealthModel"]) == 2
    assert len(b.edges_of("WATCHES")) == 1
