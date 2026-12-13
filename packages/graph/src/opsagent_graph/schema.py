"""Neo4j schema migrations: uniqueness constraints, lookup indexes and vector indexes.

Each migration runs once and is recorded as a ``(:SchemaMigration {version})`` node, so
``migrate`` is safe to run on every start. Statements use ``IF NOT EXISTS`` as well, so a
half-applied migration can simply run again. Community Edition supports uniqueness
constraints and vector indexes (5.11+), not property-existence constraints.
"""

from dataclasses import dataclass
from typing import LiteralString, cast

from neo4j import Driver

from opsagent_graph.model import NODE_KEYS

# text-embedding-3-small (infra/agent-lz/main.bicepparam).
DEFAULT_EMBEDDING_DIMENSIONS = 1536


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    statements: tuple[str, ...]


def _constraints() -> tuple[str, ...]:
    return tuple(
        f"CREATE CONSTRAINT {label.lower()}_{key}_unique IF NOT EXISTS "
        f"FOR (n:{label}) REQUIRE n.{key} IS UNIQUE"
        for label, key in NODE_KEYS.items()
    )


def migrations(embedding_dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS) -> list[Migration]:
    vector = (
        "CREATE VECTOR INDEX {name} IF NOT EXISTS FOR (n:{label}) ON n.embedding "
        "OPTIONS {{indexConfig: {{`vector.dimensions`: {dims}, "
        "`vector.similarity_function`: 'cosine'}}}}"
    )
    return [
        Migration(1, "uniqueness constraints on node keys", _constraints()),
        Migration(
            2,
            "lookup indexes for common filters",
            (
                "CREATE INDEX resource_type IF NOT EXISTS FOR (n:Resource) ON (n.type)",
                "CREATE INDEX resource_name IF NOT EXISTS FOR (n:Resource) ON (n.name)",
                "CREATE INDEX resource_rg IF NOT EXISTS FOR (n:Resource) ON (n.resourceGroup)",
                "CREATE INDEX resource_last_seen IF NOT EXISTS FOR (n:Resource) ON (n.lastSeen)",
                "CREATE INDEX run_started IF NOT EXISTS FOR (n:Run) ON (n.startedAt)",
            ),
        ),
        Migration(
            3,
            "vector indexes for episodic memory",
            (
                vector.format(name="episode_embedding", label="Episode", dims=embedding_dimensions),
                vector.format(name="lesson_embedding", label="Lesson", dims=embedding_dimensions),
            ),
        ),
        Migration(
            4,
            "health models (M7)",
            (
                "CREATE CONSTRAINT healthmodel_id_unique IF NOT EXISTS "
                "FOR (n:HealthModel) REQUIRE n.id IS UNIQUE",
            ),
        ),
    ]


def applied_versions(driver: Driver, database: str | None = None) -> set[int]:
    records, _, _ = driver.execute_query(
        "MATCH (m:SchemaMigration) RETURN m.version AS version", database_=database
    )
    return {int(r["version"]) for r in records}


def migrate(
    driver: Driver,
    database: str | None = None,
    embedding_dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
) -> list[int]:
    """Apply pending migrations in order. Returns the versions applied by this call."""
    done = applied_versions(driver, database)
    applied: list[int] = []
    for m in migrations(embedding_dimensions):
        if m.version in done:
            continue
        for stmt in m.statements:
            driver.execute_query(cast(LiteralString, stmt), database_=database)
        driver.execute_query(
            "MERGE (m:SchemaMigration {version: $v}) "
            "SET m.description = $d, m.appliedAt = datetime()",
            v=m.version,
            d=m.description,
            database_=database,
        )
        applied.append(m.version)
    return applied
