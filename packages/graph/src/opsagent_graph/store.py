"""Neo4j access: batched writes for sync jobs and a read-only reader for the agent (FR-9).

Community Edition has no role-based access control, so read-only is enforced twice: queries
run in READ access mode (the server refuses writes there) and a keyword guard rejects write
clauses before they are sent.
"""

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, LiteralString, cast

from neo4j import READ_ACCESS, Driver, GraphDatabase, ManagedTransaction

from opsagent_core import Settings
from opsagent_graph.model import NODE_KEYS, Edge, GraphBatch, Node

MAX_ROWS = 500

_WRITE_CLAUSES = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|LOAD\s+CSV|FOREACH|ALTER|GRANT|DENY|REVOKE"
    r"|START\s+DATABASE|STOP\s+DATABASE|TERMINATE|ENABLE|DISABLE)\b|\bCALL\s+(apoc|db\.create|dbms)\.",
    re.IGNORECASE,
)
_STRINGS_AND_COMMENTS = re.compile(
    r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|//[^\n]*|/\*.*?\*/", re.S
)


class ReadOnlyQueryError(ValueError):
    """A query given to the read-only reader contains a write clause."""


def assert_read_only(cypher: str) -> None:
    """Reject Cypher that could write. String literals and comments are ignored."""
    bare = _STRINGS_AND_COMMENTS.sub("''", cypher)
    m = _WRITE_CLAUSES.search(bare)
    if m:
        raise ReadOnlyQueryError(f"read-only queries only: '{m.group(0).strip()}' is not allowed")


def open_driver(settings: Settings) -> Driver:
    password = settings.neo4j_password.get_secret_value() if settings.neo4j_password else ""
    # Server notifications (e.g. "label does not exist yet" on an empty graph) are noise here.
    return GraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_user, password),
        notifications_min_severity="OFF",
    )


def _to_neo4j(value: object) -> object:
    """Neo4j properties are scalars or lists of scalars; maps become JSON strings."""
    if _scalar_list(value) or not isinstance(value, Mapping | list | tuple):
        return value
    return json.dumps(value, sort_keys=True, default=str)


def _scalar_list(value: object) -> bool:
    if not isinstance(value, list | tuple):
        return False
    items = cast(Sequence[object], value)
    return all(isinstance(v, str | int | float | bool) for v in items)


def _props(props: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _to_neo4j(v) for k, v in props.items() if v is not None}


class GraphWriter:
    """Upserts a ``GraphBatch`` and reconciles what a source no longer reports."""

    def __init__(self, driver: Driver, database: str | None = None) -> None:
        self._driver = driver
        self._db = database

    def write(self, batch: GraphBatch, *, source: str, seen_at: str | None = None) -> str:
        """Upsert nodes, then edges. Every node and edge gets ``source`` and ``lastSeen``.
        Returns the ``lastSeen`` stamp used, for ``reconcile``."""
        ts = seen_at or datetime.now(UTC).isoformat()
        by_label: dict[str, list[Node]] = defaultdict(list)
        for n in batch.nodes.values():
            by_label[n.label].append(n)
        for label, nodes in by_label.items():
            key = NODE_KEYS[label]
            rows = [{"key": n.key, "props": _props(n.props)} for n in nodes]
            self._run(
                f"UNWIND $rows AS row MERGE (n:{label} {{{key}: row.key}}) "
                "SET n += row.props, n.lastSeen = $ts, n.source = $source",
                rows=rows,
                ts=ts,
                source=source,
            )
        by_shape: dict[tuple[str, str, str], list[Edge]] = defaultdict(list)
        for e in batch.edges.values():
            by_shape[(e.type, e.from_label, e.to_label)].append(e)
        for (rel, fl, tl), edges in by_shape.items():
            rows = [{"from": e.from_key, "to": e.to_key, "props": _props(e.props)} for e in edges]
            self._run(
                f"UNWIND $rows AS row "
                f"MATCH (a:{fl} {{{NODE_KEYS[fl]}: row.from}}) "
                f"MATCH (b:{tl} {{{NODE_KEYS[tl]}: row.to}}) "
                f"MERGE (a)-[r:{rel}]->(b) "
                "SET r += row.props, r.lastSeen = $ts, r.source = $source",
                rows=rows,
                ts=ts,
                source=source,
            )
        return ts

    def reconcile(self, *, source: str, seen_at: str, labels: Sequence[str]) -> None:
        """Delete edges, and nodes with the given labels, from ``source`` not seen at
        ``seen_at``. Only for full syncs: an incremental sync may not see everything."""
        self._run(
            "MATCH ()-[r]->() WHERE r.source = $source AND r.lastSeen < $ts DELETE r",
            source=source,
            ts=seen_at,
        )
        for label in labels:
            if label not in NODE_KEYS:
                raise ValueError(f"unknown label {label!r}")
            self._run(
                f"MATCH (n:{label}) WHERE n.source = $source AND n.lastSeen < $ts DETACH DELETE n",
                source=source,
                ts=seen_at,
            )

    def _run(self, cypher: str, **params: Any) -> None:
        # Labels and types come from the fixed vocabulary in model.py, never from callers.
        self._driver.execute_query(cast(LiteralString, cypher), params, database_=self._db)


class Neo4jGraph:
    """Read-only access to the estate graph; implements ``opsagent_core.GraphReader``."""

    def __init__(self, driver: Driver, database: str | None = None) -> None:
        self._driver = driver
        self._db = database

    def query(
        self, cypher: str, params: Mapping[str, Any] | None = None, limit: int = MAX_ROWS
    ) -> list[dict[str, Any]]:
        assert_read_only(cypher)
        limit = max(1, min(limit, MAX_ROWS))

        def work(tx: ManagedTransaction) -> list[dict[str, Any]]:
            result = tx.run(cast(LiteralString, cypher), dict(params or {}))
            rows: list[dict[str, Any]] = []
            for record in result:
                if len(rows) >= limit:
                    break
                rows.append(record.data())
            return rows

        with self._driver.session(database=self._db, default_access_mode=READ_ACCESS) as s:
            return s.execute_read(work)
