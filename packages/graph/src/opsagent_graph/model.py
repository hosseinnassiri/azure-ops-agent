"""Plain value types for graph writes, so sync jobs stay pure and testable.

Labels, key properties and relationship types are a fixed vocabulary (the spec's data model).
The writer only ever interpolates names from these sets into Cypher, never caller input.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# Label -> key property. Resources are keyed by lower-cased Azure resource ID.
NODE_KEYS: dict[str, str] = {
    "Subscription": "id",
    "ResourceGroup": "id",
    "Resource": "id",
    "Workload": "name",
    "Environment": "key",
    "BicepFile": "path",
    "BicepModule": "key",
    "DeploymentStack": "id",
    "PolicyAssignment": "id",
    "Run": "id",
    "Episode": "id",
    "Lesson": "id",
    "HealthModel": "id",
}

REL_TYPES: frozenset[str] = frozenset(
    {
        "CONTAINS",
        "DEPENDS_ON",
        "PART_OF",
        "DEFINED_IN",
        "USES_MODULE",
        "NON_COMPLIANT_WITH",
        "CHANGED_BY",
        "LEARNED",
        "WATCHES",
    }
)

Scalar = str | int | float | bool | None


@dataclass(frozen=True)
class Node:
    label: str
    key: str
    props: Mapping[str, Any] = field(default_factory=dict[str, Any])

    def __post_init__(self) -> None:
        if self.label not in NODE_KEYS:
            raise ValueError(f"unknown node label {self.label!r}")


@dataclass(frozen=True)
class Edge:
    type: str
    from_label: str
    from_key: str
    to_label: str
    to_key: str
    props: Mapping[str, Any] = field(default_factory=dict[str, Any])

    def __post_init__(self) -> None:
        if self.type not in REL_TYPES:
            raise ValueError(f"unknown relationship type {self.type!r}")
        for label in (self.from_label, self.to_label):
            if label not in NODE_KEYS:
                raise ValueError(f"unknown node label {label!r}")


@dataclass
class GraphBatch:
    """Nodes and edges from one sync source. Duplicate keys merge (last write wins)."""

    nodes: dict[tuple[str, str], Node] = field(default_factory=dict[tuple[str, str], Node])
    edges: dict[tuple[str, str, str], Edge] = field(
        default_factory=dict[tuple[str, str, str], Edge]
    )

    def add_node(self, label: str, key: str, **props: Any) -> None:
        self.nodes[(label, key)] = Node(label, key, props)

    def add_edge(self, rel: str, frm: tuple[str, str], to: tuple[str, str], **props: Any) -> None:
        self.edges[(rel, frm[1], to[1])] = Edge(rel, frm[0], frm[1], to[0], to[1], props)

    def merge(self, other: "GraphBatch") -> None:
        self.nodes.update(other.nodes)
        self.edges.update(other.edges)

    def edges_of(self, rel: str) -> list[Edge]:
        return [e for e in self.edges.values() if e.type == rel]
