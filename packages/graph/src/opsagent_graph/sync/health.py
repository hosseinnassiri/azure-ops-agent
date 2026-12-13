"""Health model sync (M7): each workload environment's Azure Monitor health model and the
resources its entities watch.

  (:HealthModel {id, name, workload, environment, state})-[:PART_OF]->(:Environment)
  (:HealthModel)-[:WATCHES {entity, impact, state, metricSignals}]->(:Resource)

The models come from Resource Graph; their entities from ARM (``.../entities``), which
Resource Graph does not index. Runs after the resource sync, so the Environment and Resource
nodes the edges point at exist. Every run is a full replacement for this source.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from opsagent_graph.model import GraphBatch

SOURCE = "health_models"
API_VERSION = "2026-11-01"

QUERY = """
resources
| where type =~ 'microsoft.cloudhealth/healthmodels'
| project id = tolower(id), name, resourceGroup = tolower(resourceGroup), tags
| order by id asc
"""

ArmGet = Callable[[str], dict[str, Any] | None]
QueryFn = Callable[[str], list[dict[str, Any]]]


def _obj(x: object) -> dict[str, Any]:
    return cast(dict[str, Any], x) if isinstance(x, dict) else {}


def build_batch(models: Iterable[Mapping[str, Any]]) -> GraphBatch:
    """``models``: Resource Graph rows, each with ``entities`` (ARM entity objects). Pure."""
    b = GraphBatch()
    for m in models:
        mid = str(m["id"]).lower()
        name = str(m.get("name") or mid.rsplit("/", 1)[-1])
        tags = cast(Mapping[str, str], m.get("tags") or {})
        entities = [_obj(e) for e in cast(list[object], m.get("entities") or [])]
        empty: dict[str, Any] = {}
        root = next((e for e in entities if e.get("name") == name), empty)
        b.add_node(
            "HealthModel",
            mid,
            name=name,
            resourceGroup=m.get("resourceGroup"),
            workload=tags.get("workload"),
            environment=tags.get("environment"),
            state=_obj(root.get("properties")).get("healthState"),
            entities=len(entities),
        )
        if tags.get("workload") and tags.get("environment"):
            env = f"{tags['workload']}/{tags['environment']}"
            b.add_edge("PART_OF", ("HealthModel", mid), ("Environment", env))
        for e in entities:
            props = _obj(e.get("properties"))
            group = _obj(_obj(props.get("signalGroups")).get("azureResource"))
            rid = str(group.get("azureResourceId") or "").lower()
            if not rid:
                continue
            b.add_edge(
                "WATCHES",
                ("HealthModel", mid),
                ("Resource", rid),
                entity=e.get("name"),
                displayName=props.get("displayName"),
                impact=props.get("impact", "Standard"),
                state=props.get("healthState"),
                metricSignals=len(cast(list[object], group.get("signals") or [])),
            )
    return b


def fetch(query: QueryFn, arm_get: ArmGet) -> GraphBatch:
    """Models from Resource Graph, entities from ARM. A model whose entities can't be read
    is still a node, with no WATCHES edges."""
    rows: list[dict[str, Any]] = []
    for m in query(QUERY):
        try:
            listing = arm_get(f"{m['id']}/entities?api-version={API_VERSION}") or {}
        except Exception:
            listing = {}
        rows.append({**m, "entities": listing.get("value") or []})
    return build_batch(rows)
