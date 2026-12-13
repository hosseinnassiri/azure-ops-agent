from typing import Any

import pytest

from opsagent_graph import GraphBatch, GraphWriter, Neo4jGraph, ReadOnlyQueryError, assert_read_only
from opsagent_graph.model import Edge, Node
from opsagent_graph.schema import migrate, migrations


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (n) RETURN n LIMIT 5",
        "MATCH (n:Resource) WHERE n.name = 'create me' RETURN n",
        "MATCH (n) // DELETE n\nRETURN count(n)",
        "CALL db.index.vector.queryNodes('episode_embedding', 3, $v) YIELD node RETURN node",
    ],
)
def test_read_queries_pass(cypher: str) -> None:
    assert_read_only(cypher)


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (n) DETACH DELETE n",
        "create (n:X)",
        "MATCH (n) SET n.x = 1",
        "MERGE (n:Resource {id: 'a'})",
        "CALL apoc.periodic.iterate('x', 'y', {})",
        "LOAD CSV FROM 'http://x' AS row RETURN row",
        "MATCH (n) REMOVE n.tags",
        "DROP INDEX resource_type",
    ],
)
def test_write_queries_are_rejected(cypher: str) -> None:
    with pytest.raises(ReadOnlyQueryError):
        assert_read_only(cypher)


def test_unknown_labels_and_types_are_rejected() -> None:
    with pytest.raises(ValueError, match="label"):
        Node("Evil`) DETACH DELETE n //", "k")
    with pytest.raises(ValueError, match="relationship"):
        Edge("HACKS", "Resource", "a", "Resource", "b")


def test_writer_batches_by_label_and_shape(fake_driver: Any) -> None:
    b = GraphBatch()
    b.add_node("Resource", "/a", tags={"k": "v"}, name="a", missing=None, zones=["1", "2"])
    b.add_node("Resource", "/b")
    b.add_node("Workload", "w")
    b.add_edge("DEPENDS_ON", ("Resource", "/a"), ("Resource", "/b"), via="properties.x")
    ts = GraphWriter(fake_driver).write(b, source="test", seen_at="2026-01-01T00:00:00Z")
    assert ts == "2026-01-01T00:00:00Z"
    queries = [q for q, _ in fake_driver.calls]
    assert sum("MERGE (n:Resource {id: row.key})" in q for q in queries) == 1
    assert sum("MERGE (n:Workload {name: row.key})" in q for q in queries) == 1
    edge_q, edge_p = next((q, p) for q, p in fake_driver.calls if "DEPENDS_ON" in q)
    assert "MATCH (a:Resource {id: row.from})" in edge_q
    assert edge_p["rows"] == [{"from": "/a", "to": "/b", "props": {"via": "properties.x"}}]
    res_rows = next(p for q, p in fake_driver.calls if "Resource {id" in q and "MERGE (n" in q)[
        "rows"
    ]
    props = next(r["props"] for r in res_rows if r["key"] == "/a")
    assert props == {"tags": '{"k": "v"}', "name": "a", "zones": ["1", "2"]}


def test_reconcile_deletes_stale(fake_driver: Any) -> None:
    GraphWriter(fake_driver).reconcile(source="s", seen_at="t", labels=["Resource"])
    queries = [q for q, _ in fake_driver.calls]
    assert any("DELETE r" in q for q in queries)
    assert any("MATCH (n:Resource)" in q and "DETACH DELETE" in q for q in queries)
    with pytest.raises(ValueError, match="unknown label"):
        GraphWriter(fake_driver).reconcile(source="s", seen_at="t", labels=["Nope"])


def test_reader_uses_read_mode_and_caps_rows(make_driver: Any) -> None:
    driver = make_driver(rows=[{"i": i} for i in range(800)])
    g = Neo4jGraph(driver)  # type: ignore[arg-type]
    assert len(g.query("MATCH (n) RETURN n")) == 500
    assert len(g.query("MATCH (n) RETURN n", limit=3)) == 3
    assert driver.access_modes == ["READ", "READ"]
    with pytest.raises(ReadOnlyQueryError):
        g.query("MATCH (n) DELETE n")


def test_migrations_cover_every_label_and_vector_index() -> None:
    ms = migrations(embedding_dimensions=8)
    assert [m.version for m in ms] == sorted(m.version for m in ms)
    stmts = [s for m in ms for s in m.statements]
    assert any("FOR (n:Resource) REQUIRE n.id IS UNIQUE" in s for s in stmts)
    assert any("episode_embedding" in s and "`vector.dimensions`: 8" in s for s in stmts)
    assert all("IF NOT EXISTS" in s for s in stmts)


def test_migrate_skips_applied_versions(make_driver: Any) -> None:
    driver = make_driver(rows=[{"version": 1}, {"version": 2}])
    applied = migrate(driver)  # type: ignore[arg-type]
    assert applied == [3, 4]
    # migration 1's constraints are not re-run; 4 adds only the HealthModel one
    unique = [q for q, _ in driver.calls if "REQUIRE n.id IS UNIQUE" in q]
    assert unique == [
        "CREATE CONSTRAINT healthmodel_id_unique IF NOT EXISTS "
        "FOR (n:HealthModel) REQUIRE n.id IS UNIQUE"
    ]
