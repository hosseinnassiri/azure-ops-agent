"""Resource Graph sync (FR-6): every resource in the POC subscription, with DEPENDS_ON
edges inferred from the references inside each resource.

Inference is generic: any string in a resource's ``properties``, ``identity`` or
``managedBy`` that is a resource ID (or a child of one, such as a subnet of a VNet) of
another resource in the estate becomes ``(this)-[:DEPENDS_ON {via}]->(that)``, where
``via`` is the property path. That covers subnets, private endpoints
(privateLinkServiceId), user-assigned identities, Container Apps environments, SQL
databases on their server, and so on, without a rule per resource type. Diagnostic
settings are not in Resource Graph, so they are not covered yet.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, cast

from opsagent_graph.model import GraphBatch

SOURCE = "resource_graph"

QUERY = """
resources
| project id = tolower(id), name, type = tolower(type), location,
    resourceGroup = tolower(resourceGroup), subscriptionId, tags, sku, kind, identity,
    managedBy = tolower(managedBy), properties
| order by id asc
"""

RG_QUERY = """
resourcecontainers
| where type =~ 'microsoft.resources/subscriptions/resourcegroups'
    or type =~ 'microsoft.resources/subscriptions'
| project id = tolower(id), name, type = tolower(type), location, subscriptionId, tags
"""

_RESOURCE_ID = re.compile(r"^/subscriptions/[^/]+/resourcegroups/[^/]+/providers/.+", re.I)

# Property paths that are never dependencies (self links, provisioning metadata).
_IGNORED_PATHS = ("properties.provisioningState", "properties.outputs")

Row = Mapping[str, Any]


def _walk(value: object, path: str) -> Iterator[tuple[str, str]]:
    """Yield (path, string) for every string inside nested dicts and lists."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, Mapping):
        for k, v in cast(Mapping[str, object], value).items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
            # Keys can be IDs too (identity.userAssignedIdentities).
            yield f"{path}[key]", str(k)
    elif isinstance(value, list):
        for v in cast(list[object], value):
            yield from _walk(v, f"{path}[]")


def _owner(ref: str, known: set[str]) -> str | None:
    """The known resource that ``ref`` is, or is a child of (longest prefix wins)."""
    ref = ref.lower().rstrip("/")
    if not _RESOURCE_ID.match(ref):
        return None
    parts = ref.split("/")
    # Resource IDs have an even number of segments after 'providers/<ns>'; walk up by pairs.
    # Shortest ID: /subscriptions/s/resourcegroups/g/providers/ns/type/name (9 parts).
    while len(parts) >= 9:  # noqa: PLR2004
        candidate = "/".join(parts)
        if candidate in known:
            return candidate
        parts = parts[:-2]
    return None


def _parent(resource_id: str, known: set[str]) -> str | None:
    """For a child resource (e.g. a SQL database), its parent resource if known."""
    parts = resource_id.split("/")
    return _owner("/".join(parts[:-2]), known) if len(parts) > 9 else None  # noqa: PLR2004


def _env_key(workload: str, env: str) -> str:
    return f"{workload}/{env}"


def build_batch(resources: Iterable[Row], containers: Iterable[Row] = ()) -> GraphBatch:
    """Turn Resource Graph rows into nodes and edges. Pure; no I/O."""
    rows = list(resources)
    known = {str(r["id"]).lower() for r in rows}
    b = GraphBatch()

    for c in containers:
        cid = str(c["id"]).lower()
        if str(c["type"]).lower() == "microsoft.resources/subscriptions":
            b.add_node(
                "Subscription", cid, name=c.get("name"), subscriptionId=c.get("subscriptionId")
            )
        else:
            sub = f"/subscriptions/{str(c['subscriptionId']).lower()}"
            b.add_node(
                "ResourceGroup",
                cid,
                name=str(c.get("name", "")).lower(),
                location=c.get("location"),
                tags=c.get("tags") or {},
            )
            b.add_node("Subscription", sub, subscriptionId=c.get("subscriptionId"))
            b.add_edge("CONTAINS", ("Subscription", sub), ("ResourceGroup", cid))
            _part_of(b, ("ResourceGroup", cid), c.get("tags"))

    for r in rows:
        rid = str(r["id"]).lower()
        tags = cast(Mapping[str, str], r.get("tags") or {})
        sku = cast(Mapping[str, Any], r.get("sku") or {})
        b.add_node(
            "Resource",
            rid,
            name=r.get("name"),
            type=r.get("type"),
            location=r.get("location"),
            resourceGroup=r.get("resourceGroup"),
            kind=r.get("kind") or None,
            sku=sku.get("name") if sku else None,
            tags=tags,
            workload=tags.get("workload"),
            environment=tags.get("environment"),
            properties=r.get("properties") or {},
        )
        rg_id = (
            f"/subscriptions/{str(r['subscriptionId']).lower()}/resourcegroups/{r['resourceGroup']}"
        )
        b.add_node("ResourceGroup", rg_id, name=r.get("resourceGroup"))
        b.add_edge("CONTAINS", ("ResourceGroup", rg_id), ("Resource", rid))
        _part_of(b, ("Resource", rid), tags)

        parent = _parent(rid, known)
        if parent and parent != rid:
            b.add_edge("DEPENDS_ON", ("Resource", rid), ("Resource", parent), via="parent")

        refs = {
            "properties": r.get("properties"),
            "identity": r.get("identity"),
            "managedBy": r.get("managedBy"),
        }
        for path, text in _walk(refs, ""):
            if path.startswith(_IGNORED_PATHS):
                continue
            target = _owner(text, known)
            if target and target != rid and not rid.startswith(target + "/"):
                b.add_edge(
                    "DEPENDS_ON",
                    ("Resource", rid),
                    ("Resource", target),
                    via=path.replace("[key]", ""),
                )
    return b


def _part_of(b: GraphBatch, node: tuple[str, str], tags: object) -> None:
    t = cast(Mapping[str, str], tags or {})
    workload, env = t.get("workload"), t.get("environment")
    if not workload:
        return
    b.add_node("Workload", workload)
    if env:
        key = _env_key(workload, env)
        b.add_node("Environment", key, name=env, workload=workload)
        b.add_edge("PART_OF", ("Environment", key), ("Workload", workload))
        b.add_edge("PART_OF", node, ("Environment", key))
    else:
        b.add_edge("PART_OF", node, ("Workload", workload))


QueryFn = Callable[[str], list[dict[str, Any]]]


def fetch(query: QueryFn) -> GraphBatch:
    """Run both Resource Graph queries through ``query`` and build the batch."""
    return build_batch(query(QUERY), query(RG_QUERY))
