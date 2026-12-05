from typing import Any

from opsagent_graph.sync.resource_graph import build_batch, fetch


def deps(batch: Any) -> set[tuple[str, str, str]]:
    return {
        (e.from_key.rsplit("/", 1)[-1], e.to_key.rsplit("/", 1)[-1], e.props["via"])
        for e in batch.edges_of("DEPENDS_ON")
    }


def test_infers_dependencies_from_references(estate: list[dict[str, Any]]) -> None:
    d = deps(build_batch(estate))
    assert ("pe-kv", "vnet-refapi-dev", "properties.subnet.id") in d
    assert (
        "pe-kv",
        "kv1",
        "properties.privateLinkServiceConnections[].properties.privateLinkServiceId",
    ) in d
    assert ("ca-refapi-api", "id-refapi-dev", "identity.userAssignedIdentities") in d
    assert ("ca-refapi-api", "cae", "properties.managedEnvironmentId") in d
    assert ("app", "sql1", "parent") in d


def test_ignores_unknown_targets_self_links_and_provisioning(estate: list[dict[str, Any]]) -> None:
    d = deps(build_batch(estate))
    assert not any(src == "outside" for src, _, _ in d)
    assert not any(src == dst for src, dst, _ in d)
    assert not any(via.startswith("properties.outputs") for _, _, via in d)


def test_resources_have_containment_and_tags(estate: list[dict[str, Any]], ids: Any) -> None:
    b = build_batch(estate)
    kv = b.nodes[("Resource", ids.rid("Microsoft.KeyVault/vaults/kv1"))]
    assert kv.props["sku"] == "standard"
    assert kv.props["workload"] == "refapi"
    assert ("CONTAINS", ids.RG, kv.key) in b.edges
    assert ("PART_OF", kv.key, "refapi/dev") in b.edges
    assert ("PART_OF", "refapi/dev", "refapi") in b.edges
    assert b.nodes[("Environment", "refapi/dev")].props == {"name": "dev", "workload": "refapi"}


def test_resource_groups_and_subscription_from_containers(ids: Any) -> None:
    containers = [
        {
            "id": f"/subscriptions/{ids.SUB}",
            "type": "microsoft.resources/subscriptions",
            "name": "vs",
            "subscriptionId": ids.SUB,
        },
        {
            "id": ids.RG,
            "type": "microsoft.resources/subscriptions/resourcegroups",
            "name": "rg-refapi-dev",
            "location": "canadacentral",
            "subscriptionId": ids.SUB,
            "tags": ids.TAGS,
        },
    ]
    b = build_batch([], containers)
    assert ("Subscription", f"/subscriptions/{ids.SUB}") in b.nodes
    assert ("CONTAINS", f"/subscriptions/{ids.SUB}", ids.RG) in b.edges
    assert ("PART_OF", ids.RG, "refapi/dev") in b.edges


def test_fetch_runs_both_queries() -> None:
    seen: list[str] = []

    def query(kql: str) -> list[dict[str, Any]]:
        seen.append(kql)
        return []

    fetch(query)
    assert len(seen) == 2
    assert "resourcecontainers" in seen[1]
