"""Narrow interfaces so the LLM, tracing and graph backends can be swapped by config.

NFR portability: moving from Langfuse to self-hosted LangSmith, or from Neo4j Community to
Enterprise, should only touch an adapter that implements one of these protocols.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Tracer(Protocol):
    """Returns LangChain callback handlers for a run and a link to its trace."""

    def callbacks(self, run_id: str, tags: Mapping[str, str]) -> Sequence[Any]: ...

    def trace_url(self, run_id: str) -> str | None: ...


@runtime_checkable
class GraphReader(Protocol):
    """Read-only access to the estate graph (FR-9)."""

    def query(
        self, cypher: str, params: Mapping[str, Any] | None = None, limit: int = 500
    ) -> list[dict[str, Any]]: ...


class NullTracer:
    """Tracer used when tracing is off (local dev, unit tests)."""

    def callbacks(self, run_id: str, tags: Mapping[str, str]) -> Sequence[Any]:
        del run_id, tags
        return []

    def trace_url(self, run_id: str) -> str | None:
        del run_id
        return None


@runtime_checkable
class Embedder(Protocol):
    """Turns text into an embedding vector (Foundry text-embedding-3-small in the POC)."""

    def embed(self, text: str) -> list[float]: ...
