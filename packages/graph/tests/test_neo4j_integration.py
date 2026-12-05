"""Runs against a real Neo4j when OPSAGENT_TEST_NEO4J_URI is set, e.g. the local stack:
OPSAGENT_TEST_NEO4J_URI=bolt://localhost:7687 OPSAGENT_TEST_NEO4J_PASSWORD=... uv run pytest
It writes test nodes with source 'itest' and removes them afterwards."""

import os
from typing import Any

import pytest

from opsagent_graph import GraphWriter, Neo4jGraph, migrate
from opsagent_graph.sync.resource_graph import build_batch

URI = os.environ.get("OPSAGENT_TEST_NEO4J_URI")
pytestmark = pytest.mark.skipif(not URI, reason="OPSAGENT_TEST_NEO4J_URI not set")


def _isolated(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Own workload and environment names, so the test never touches synced nodes.
    return [{**r, "tags": {"workload": "itest-wl", "environment": "itest"}} for r in rows]


def test_migrate_write_query_impact_roundtrip(estate: list[dict[str, Any]]) -> None:
    from neo4j import GraphDatabase  # noqa: PLC0415

    from opsagent_tools.graph import impact_of  # noqa: PLC0415

    auth = ("neo4j", os.environ.get("OPSAGENT_TEST_NEO4J_PASSWORD", ""))
    with GraphDatabase.driver(URI or "", auth=auth) as driver:
        migrate(driver)
        assert migrate(driver) == []
        writer = GraphWriter(driver)
        try:
            ts = writer.write(build_batch(_isolated(estate)), source="itest")
            graph = Neo4jGraph(driver)
            rows = graph.query("MATCH (r:Resource {source: 'itest'}) RETURN count(r) AS n")
            assert rows[0]["n"] == len(estate)
            kv = next(r for r in estate if r["type"] == "microsoft.keyvault/vaults")["id"]
            result = impact_of(graph, kv, hops=2)
            assert any("pe-kv" in n for n in result["depended_on_by"])
            writer.reconcile(source="itest", seen_at=ts + "Z", labels=["Resource"])
            rows = graph.query("MATCH (r:Resource {source: 'itest'}) RETURN count(r) AS n")
            assert rows[0]["n"] == 0
        finally:
            driver.execute_query("MATCH (n) WHERE n.source = 'itest' DETACH DELETE n")
