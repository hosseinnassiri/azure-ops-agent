"""Langfuse tracer (``opsagent_core.interfaces.Tracer``). Keys come from LANGFUSE_PUBLIC_KEY,
LANGFUSE_SECRET_KEY and LANGFUSE_HOST, which scripts/local-env.sh writes to local/.env."""

from collections.abc import Mapping, Sequence
from typing import Any

from langfuse import Langfuse
from langfuse.langchain import CallbackHandler

from opsagent_core import Settings
from opsagent_core.interfaces import NullTracer, Tracer


class LangfuseTracer:
    def __init__(self, client: Langfuse | None = None) -> None:
        self._client = client or Langfuse()
        self._trace_ids: dict[str, str] = {}

    def callbacks(self, run_id: str, tags: Mapping[str, str]) -> Sequence[Any]:
        del tags  # sent as run metadata, which the handler records
        trace_id = self._client.create_trace_id(seed=run_id)
        self._trace_ids[run_id] = trace_id
        return [CallbackHandler(trace_context={"trace_id": trace_id})]

    def trace_url(self, run_id: str) -> str | None:
        trace_id = self._trace_ids.get(run_id)
        return self._client.get_trace_url(trace_id=trace_id) if trace_id else None

    def flush(self) -> None:
        self._client.flush()


def make_tracer(settings: Settings) -> Tracer:
    if settings.tracing_backend == "langfuse":
        host = str(settings.langfuse_host) if settings.langfuse_host else None
        return LangfuseTracer(Langfuse(host=host) if host else None)
    return NullTracer()
