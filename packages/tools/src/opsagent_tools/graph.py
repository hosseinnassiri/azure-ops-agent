"""Graph tools for the agent (FR-9). The agent reads the estate graph only through these:

- ``graph_query``: read-only Cypher, at most 500 rows
- ``impact_of``: what a resource depends on and what depends on it, 1 to 3 hops
- ``similar_episodes``: past runs most like a description, with their lessons

They take a ``GraphReader`` and an ``Embedder``, so tests and other graph backends need no
Neo4j.
"""

import json
from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from opsagent_core.interfaces import Embedder, GraphReader

MAX_HOPS = 3

# Hops are validated to 1..3 and formatted into the pattern; Cypher cannot parameterise them.
_IMPACT = """
MATCH (r:Resource {{id: $id}})
CALL {{
  WITH r
  MATCH p = (r)-[:DEPENDS_ON*1..{hops}]->(:Resource)
  RETURN p, 'depends_on' AS direction
  UNION
  WITH r
  MATCH p = (:Resource)-[:DEPENDS_ON*1..{hops}]->(r)
  RETURN p, 'depended_on_by' AS direction
}}
UNWIND relationships(p) AS rel
WITH DISTINCT rel, direction, startNode(rel) AS a, endNode(rel) AS b
RETURN direction, a.id AS from, a.type AS fromType, b.id AS to, b.type AS toType,
       rel.via AS via
"""

_RESOURCE = """
MATCH (r:Resource {id: $id})
OPTIONAL MATCH (r)-[:PART_OF]->(e:Environment)
OPTIONAL MATCH (r)-[:DEFINED_IN]->(s:DeploymentStack)
RETURN r.id AS id, r.name AS name, r.type AS type, r.resourceGroup AS resourceGroup,
       e.key AS environment, s.name AS stack
"""

# Health models (M7) whose entities watch any of the resources.
_WATCHED = """
MATCH (h:HealthModel)-[w:WATCHES]->(r:Resource)
WHERE r.id IN $ids
RETURN r.id AS resource, h.name AS model, w.entity AS entity, w.impact AS impact,
       w.state AS state
"""

_SIMILAR = """
CALL db.index.vector.queryNodes('episode_embedding', $k, $vector) YIELD node, score
OPTIONAL MATCH (node)-[:LEARNED]->(l:Lesson)
RETURN node.id AS id, node.summary AS summary, node.outcome AS outcome,
       toString(node.createdAt) AS createdAt, score, collect(l.summary) AS lessons
ORDER BY score DESC
"""


def impact_of(reader: GraphReader, resource_id: str, hops: int = 2) -> dict[str, Any]:
    """Dependency subgraph around one resource, as JSON-ready data."""
    if not 1 <= hops <= MAX_HOPS:
        raise ValueError(f"hops must be between 1 and {MAX_HOPS}")
    rid = resource_id.strip().lower()
    found = reader.query(_RESOURCE, {"id": rid}, limit=1)
    if not found:
        return {"resource": None, "error": f"no resource with id {rid} in the graph"}
    edges = reader.query(_IMPACT.format(hops=hops), {"id": rid})
    nodes = sorted({e["from"] for e in edges} | {e["to"] for e in edges} | {rid})
    watched = reader.query(_WATCHED, {"ids": nodes})
    return {
        "resource": found[0],
        "hops": hops,
        "depends_on": sorted({e["to"] for e in edges if e["direction"] == "depends_on"} - {rid}),
        "depended_on_by": sorted(
            {e["from"] for e in edges if e["direction"] == "depended_on_by"} - {rid}
        ),
        "nodes": nodes,
        "edges": [
            {"from": e["from"], "to": e["to"], "via": e.get("via")}
            for e in sorted(edges, key=lambda e: (e["from"], e["to"]))
        ],
        # Health model entities that watch these resources: a change here shows up there.
        "health_entities": sorted(
            (
                {k: w.get(k) for k in ("resource", "model", "entity", "impact", "state")}
                for w in watched
            ),
            key=lambda w: (str(w["model"]), str(w["entity"])),
        ),
    }


def similar_episodes(
    reader: GraphReader, embedder: Embedder, text: str, k: int = 5
) -> list[dict[str, Any]]:
    k = max(1, min(k, 20))
    return reader.query(_SIMILAR, {"k": k, "vector": embedder.embed(text)}, limit=k)


def _json(value: object) -> str:
    return json.dumps(value, default=str, indent=1)


def make_graph_tools(reader: GraphReader, embedder: Embedder | None = None) -> list[BaseTool]:
    """LangChain tools bound to a reader. ``similar_episodes`` needs an embedder."""

    def graph_query(cypher: str, params: dict[str, Any] | None = None) -> str:
        """Run a read-only Cypher query on the estate graph and return up to 500 rows as
        JSON. Nodes: Resource (id = lower-case Azure resource ID, name, type, resourceGroup,
        location, sku, workload, environment), ResourceGroup, Subscription, Workload,
        Environment (key 'workload/env'), BicepFile (path), BicepModule (key
        'avm/...@version'), DeploymentStack, PolicyAssignment, Run, Episode, Lesson,
        HealthModel (id, name, workload, environment, state). Relationships: CONTAINS,
        DEPENDS_ON {via}, PART_OF, DEFINED_IN, USES_MODULE, NON_COMPLIANT_WITH, CHANGED_BY,
        LEARNED, WATCHES {entity, impact, state} (HealthModel to Resource). Write clauses
        are rejected."""
        try:
            return _json(reader.query(cypher, params or {}))
        except ValueError as exc:
            return f"error: {exc}"

    def impact_of_tool(resource_id: str, hops: int = 2) -> str:
        """Show what a resource depends on and what depends on it, within 1 to 3 hops
        of DEPENDS_ON, with the property each dependency comes from, and the health model
        entities that watch any of them (so you know which entity a change can turn red).
        Use before any change to judge its blast radius. resource_id is the full Azure
        resource ID."""
        try:
            return _json(impact_of(reader, resource_id, hops))
        except ValueError as exc:
            return f"error: {exc}"

    tools: list[BaseTool] = [
        StructuredTool.from_function(graph_query, name="graph_query"),
        StructuredTool.from_function(impact_of_tool, name="impact_of"),
    ]
    if embedder is not None:
        emb = embedder

        def similar_episodes_tool(text: str, k: int = 5) -> str:
            """Find past runs (episodes) most similar to a description, with their outcome
            and lessons learned. Use before planning a change or a fix."""
            return _json(similar_episodes(reader, emb, text, k))

        tools.append(StructuredTool.from_function(similar_episodes_tool, name="similar_episodes"))
    return tools


ToolFactory = Callable[[GraphReader, Embedder | None], list[BaseTool]]
