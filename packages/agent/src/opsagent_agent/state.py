"""Durable run state (M10 slice 1): what lets a run outlive the process that started it.

Four pieces, each on a small document store:

- **Checkpoints and the long-term store** (LangGraph): ``memory``, ``postgres`` (the PC) or
  ``cosmos`` (Azure Cosmos DB for NoSQL, serverless, with the agent's managed identity).
- **Thread registry with a lease**: one run per thread at a time. A run that finds the
  thread leased by another live run stops with :class:`ThreadBusyError`; a crashed run's
  lease runs out after ``thread_lease_minutes``.
- **Run records**: one document per run (trigger, thread, requester, status, tokens, cost,
  the answer's first lines), so unattended runs leave an audit trail without Langfuse.
- **Pause flag** (kill switch): ``opsagent pause`` sets it; jobs refuse to start and
  :class:`PauseMiddleware` stops a running agent at its next model or tool call.

Registry, run records and the flag use Cosmos DB whenever ``OPSAGENT_COSMOS_ENDPOINT`` is
set (so ``opsagent pause`` on the PC reaches the jobs in Azure), and JSON files under
``.opsagent/state/`` otherwise. Transcripts are JSON files under ``.opsagent/transcripts/``,
which the agent image links to the Azure Files state share.
"""

import json
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from opsagent_core import Settings

if TYPE_CHECKING:
    from opsagent_agent.learning import LessonStore
    from opsagent_agent.wakeups import WakeupStore

log = logging.getLogger(__name__)

THREADS, RUNS, CONTROL, WAKEUPS, GOALS, LESSONS = (
    "threads",
    "runs",
    "control",
    "wakeups",
    "goals",
    "lessons",
)
CHECKPOINTS, STORE = "checkpoints", "store"
PAUSE_ID = "pause"
PAUSED_PREFIX = "paused"
MAX_TEXT = 4000
"""Characters kept per message or tool argument in a transcript."""


class StateError(RuntimeError):
    """The state store refused or could not be reached."""


class ConflictError(StateError):
    """The document changed since it was read (or already exists on create)."""


class ThreadBusyError(StateError):
    """Another live run holds the thread's lease."""


class AgentPausedError(StateError):
    """The pause flag is set (``opsagent resume`` clears it)."""


# --- document stores -------------------------------------------------------------------------


class DocStore(Protocol):
    """A container of JSON documents keyed by ``id``, with optimistic concurrency."""

    def read(self, doc_id: str) -> tuple[dict[str, Any], str] | None:
        """The document and its etag, or None."""
        ...

    def write(self, doc: Mapping[str, Any], etag: str | None) -> str:
        """Replace the document if its etag still matches, or create it when ``etag`` is
        None. Raises :class:`ConflictError` otherwise. Returns the new etag."""
        ...

    def upsert(self, doc: Mapping[str, Any]) -> None: ...

    def recent(self, limit: int, order_by: str) -> list[dict[str, Any]]:
        """Up to ``limit`` documents, newest ``order_by`` first."""
        ...


class FileDocs:
    """One JSON file per document (the PC, tests). The etag is a token stored in the file;
    a lock file makes compare-and-write atomic between processes on one machine."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory

    def _path(self, doc_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in doc_id)
        return self.dir / f"{safe}.json"

    @contextmanager
    def _lock(self, doc_id: str) -> Generator[None]:
        self.dir.mkdir(parents=True, exist_ok=True)
        lock = self._path(doc_id).with_suffix(".lock")
        deadline = time.monotonic() + 10
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                if time.monotonic() > deadline:
                    lock.unlink(missing_ok=True)  # a crashed writer's lock
                    continue
                time.sleep(0.02)
        try:
            yield
        finally:
            os.close(fd)
            lock.unlink(missing_ok=True)

    def _load(self, doc_id: str) -> dict[str, Any] | None:
        path = self._path(doc_id)
        if not path.is_file():
            return None
        return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))

    def _save(self, doc: Mapping[str, Any]) -> str:
        etag = uuid.uuid4().hex
        data = {**doc, "_etag": etag}
        path = self._path(str(doc["id"]))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, default=str, indent=1), encoding="utf-8")
        tmp.replace(path)
        return etag

    def read(self, doc_id: str) -> tuple[dict[str, Any], str] | None:
        doc = self._load(doc_id)
        if doc is None:
            return None
        etag = str(doc.pop("_etag", ""))
        return doc, etag

    def write(self, doc: Mapping[str, Any], etag: str | None) -> str:
        doc_id = str(doc["id"])
        with self._lock(doc_id):
            current = self._load(doc_id)
            if etag is None and current is not None:
                raise ConflictError(f"{doc_id} already exists")
            if etag is not None and (current is None or current.get("_etag") != etag):
                raise ConflictError(f"{doc_id} changed")
            return self._save(doc)

    def upsert(self, doc: Mapping[str, Any]) -> None:
        with self._lock(str(doc["id"])):
            self._save(doc)

    def recent(self, limit: int, order_by: str) -> list[dict[str, Any]]:
        if not self.dir.is_dir():
            return []
        docs: list[dict[str, Any]] = []
        for path in self.dir.glob("*.json"):
            doc = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
            doc.pop("_etag", None)
            docs.append(doc)
        docs.sort(key=lambda d: str(d.get(order_by) or ""), reverse=True)
        return docs[:limit]


class CosmosDocs:
    """A Cosmos DB for NoSQL container partitioned on ``/id`` (created by infra/agent-lz:
    with Entra-only data access the agent can read and write items, not create containers)."""

    def __init__(self, container: Any) -> None:
        self.container = container

    def read(self, doc_id: str) -> tuple[dict[str, Any], str] | None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError  # noqa: PLC0415

        try:
            item = cast(dict[str, Any], self.container.read_item(doc_id, partition_key=doc_id))
        except CosmosResourceNotFoundError:
            return None
        etag = str(item.get("_etag", ""))
        return _strip(item), etag

    def write(self, doc: Mapping[str, Any], etag: str | None) -> str:
        from azure.core import MatchConditions  # noqa: PLC0415
        from azure.cosmos.exceptions import (  # noqa: PLC0415
            CosmosAccessConditionFailedError,
            CosmosResourceExistsError,
        )

        try:
            if etag is None:
                item = self.container.create_item(dict(doc))
            else:
                item = self.container.replace_item(
                    str(doc["id"]),
                    dict(doc),
                    etag=etag,
                    match_condition=MatchConditions.IfNotModified,
                )
        except (CosmosAccessConditionFailedError, CosmosResourceExistsError) as exc:
            raise ConflictError(f"{doc['id']} changed") from exc
        return str(cast(Mapping[str, Any], item).get("_etag", ""))

    def upsert(self, doc: Mapping[str, Any]) -> None:
        self.container.upsert_item(dict(doc))

    def recent(self, limit: int, order_by: str) -> list[dict[str, Any]]:
        if not order_by.isidentifier():
            raise ValueError(f"bad field {order_by!r}")
        # order_by is an identifier checked above, never user text; the limit is a parameter.
        items = self.container.query_items(
            query=f"SELECT TOP @n * FROM c ORDER BY c.{order_by} DESC",  # noqa: S608
            parameters=[{"name": "@n", "value": int(limit)}],
            enable_cross_partition_query=True,
        )
        return [_strip(cast(dict[str, Any], i)) for i in items]


def _strip(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if not k.startswith("_")}


# --- registry, run records, pause flag -------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds")


class ThreadRegistry:
    """Threads by id, with a lease so only one run works on a thread at a time."""

    def __init__(self, docs: DocStore, lease: timedelta) -> None:
        self.docs = docs
        self.lease_for = lease

    def get(self, thread_id: str) -> dict[str, Any] | None:
        found = self.docs.read(thread_id)
        return found[0] if found else None

    def acquire(self, thread_id: str, owner: str, now: datetime | None = None) -> None:
        now = now or _now()
        found = self.docs.read(thread_id)
        doc, etag = found if found else ({"id": thread_id, "created_at": _iso(now)}, None)
        holder, until = doc.get("lease_owner"), doc.get("lease_until")
        if holder and holder != owner and until and datetime.fromisoformat(until) > now:
            raise ThreadBusyError(
                f"thread {thread_id} is busy: run {holder} holds it until {until} UTC"
            )
        doc |= {
            "lease_owner": owner,
            "lease_until": _iso(now + self.lease_for),
            "last_run_id": owner,
            "updated_at": _iso(now),
        }
        try:
            self.docs.write(doc, etag)
        except ConflictError as exc:  # another run took it between the read and the write
            raise ThreadBusyError(f"thread {thread_id} is busy: another run took it") from exc

    def release(self, thread_id: str, owner: str, status: str) -> None:
        found = self.docs.read(thread_id)
        if found is None or found[0].get("lease_owner") != owner:
            return
        doc, etag = found
        doc |= {
            "lease_owner": None,
            "lease_until": None,
            "status": status,
            "updated_at": _iso(_now()),
        }
        try:
            self.docs.write(doc, etag)
        except ConflictError:
            log.warning("thread %s changed while releasing; its lease will run out", thread_id)


@dataclass
class RunRecord:
    id: str
    thread_id: str
    trigger: str
    requester: str
    kind: str
    started_at: str
    status: str = "running"
    """running, done, waiting (paused at an approval), stopped, failed."""
    ended_at: str | None = None
    tokens: int = 0
    cost: float = 0.0
    answer: str = ""
    error: str | None = None
    transcript: str | None = None
    issue: int | None = None
    """The finding issue a fix run works on: ``/approve`` on the issue finds the run by it."""
    approval: dict[str, Any] | None = None
    """What a parked run waits for: tool, environment, args, reasons."""
    prs: list[str] = field(default_factory=list[str])
    """Pull requests the run opened; the nightly learning job reads their outcome."""
    outcome: str | None = None
    """merged, closed-unmerged or open, for a run that opened a pull request (learning)."""
    reflected_at: str | None = None
    """Set once the learning job has reflected on this run."""


class RunLog:
    def __init__(self, docs: DocStore) -> None:
        self.docs = docs

    def save(self, record: RunRecord) -> None:
        self.docs.upsert(asdict(record))

    def waiting(
        self, issue: int | None = None, thread_id: str | None = None
    ) -> dict[str, Any] | None:
        """The run parked at an approval, found by finding issue or by thread. None when the
        newest run of that thread is not waiting any more (the approval was answered)."""
        recs = self.docs.recent(500, "started_at")
        if issue is not None:
            thread_id = next((str(r["thread_id"]) for r in recs if r.get("issue") == issue), None)
        if thread_id is None:
            return None
        mine = [r for r in recs if r.get("thread_id") == thread_id]
        parked = next((r for r in mine if r.get("status") == "waiting"), None)
        if parked is None:
            return None
        # Answered when a later run on the thread ended after it (times have second
        # resolution, so a run started in the same second counts as later).
        for r in mine:
            if (
                r.get("status") != "waiting"
                and r["id"] != parked["id"]
                and str(r.get("started_at")) >= str(parked.get("started_at"))
                and str(r.get("ended_at") or "") >= str(parked.get("ended_at") or "")
            ):
                return None
        return parked

    def recent(self, limit: int = 20, thread_id: str | None = None) -> list[dict[str, Any]]:
        docs = self.docs.recent(limit if thread_id is None else 500, "started_at")
        if thread_id is not None:
            docs = [d for d in docs if d.get("thread_id") == thread_id][:limit]
        return docs


class PauseFlag:
    """The kill switch. ``check`` reads at most once per ``cache_seconds``, so the middleware
    can ask before every call without a read per call."""

    def __init__(self, docs: DocStore, cache_seconds: float = 30.0) -> None:
        self.docs = docs
        self.cache_seconds = cache_seconds
        self._cached: tuple[float, dict[str, Any] | None] | None = None

    def state(self, *, fresh: bool = False) -> dict[str, Any] | None:
        """The flag document while paused, else None."""
        now = time.monotonic()
        if not fresh and self._cached and now - self._cached[0] < self.cache_seconds:
            return self._cached[1]
        found = self.docs.read(PAUSE_ID)
        doc = found[0] if found and found[0].get("paused") else None
        self._cached = (now, doc)
        return doc

    def check(self) -> None:
        doc = self.state()
        if doc is not None:
            raise AgentPausedError(pause_text(doc))

    def pause(self, reason: str, by: str) -> None:
        self.docs.upsert(
            {"id": PAUSE_ID, "paused": True, "reason": reason, "by": by, "at": _iso(_now())}
        )
        self._cached = None

    def resume(self, by: str) -> None:
        self.docs.upsert({"id": PAUSE_ID, "paused": False, "by": by, "at": _iso(_now())})
        self._cached = None


def pause_text(doc: Mapping[str, Any]) -> str:
    reason = str(doc.get("reason") or "no reason given")
    return (
        f"{PAUSED_PREFIX}: the agent was paused by {doc.get('by') or 'someone'} at "
        f"{doc.get('at') or '?'} UTC ({reason}). Nothing more runs until `opsagent resume`."
    )


class PauseMiddleware(AgentMiddleware):  # pyright: ignore[reportMissingTypeArgument]
    """Stops a running agent at its next model or tool call once the pause flag is set."""

    def __init__(self, flag: PauseFlag | Callable[[], Mapping[str, Any] | None]) -> None:
        super().__init__()
        self._state = flag.state if isinstance(flag, PauseFlag) else flag

    def _paused(self) -> str | None:
        try:
            doc = self._state()
        except Exception as exc:  # an unreachable store must not stop the work
            log.warning("pause flag unreadable: %s", exc)
            return None
        return pause_text(doc) if doc is not None else None

    def _stop_model(self) -> ModelResponse[Any] | None:
        text = self._paused()
        return ModelResponse(result=[AIMessage(content=text)]) if text else None

    def _stop_tool(self, request: ToolCallRequest) -> ToolMessage | None:
        text = self._paused()
        if text is None:
            return None
        return ToolMessage(
            content=f"{text} The tool did not run; stop and report what was done so far.",
            tool_call_id=str(request.tool_call.get("id") or ""),
            name=request.tool_call["name"],
            status="error",
        )

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Any],
    ) -> Any:
        return self._stop_model() or handler(request)

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[Any]],
    ) -> Any:
        return self._stop_model() or await handler(request)

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        return self._stop_tool(request) or handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        return self._stop_tool(request) or await handler(request)


# --- transcripts -----------------------------------------------------------------------------


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + f" ... ({len(text)} chars)"


def transcript_entries(messages: Sequence[BaseMessage]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for msg in messages:
        entry: dict[str, Any] = {"role": msg.type, "content": _clip(str(msg.text or msg.content))}
        if isinstance(msg, AIMessage) and msg.tool_calls:
            entry["tool_calls"] = [
                {"name": c["name"], "args": _clip(json.dumps(c["args"], default=str))}
                for c in msg.tool_calls
            ]
        if isinstance(msg, ToolMessage):
            entry["tool"] = msg.name
            entry["status"] = msg.status
        entries.append(entry)
    return entries


class Transcripts:
    """``<dir>/<yyyy-mm-dd>/<run_id>.json``; days older than ``keep_days`` are deleted."""

    def __init__(self, directory: Path, keep_days: int) -> None:
        self.dir = directory
        self.keep_days = keep_days

    def write(self, record: RunRecord, messages: Sequence[BaseMessage]) -> Path:
        day = self.dir / record.started_at[:10]
        day.mkdir(parents=True, exist_ok=True)
        path = day / f"{record.id}.json"
        body = {"run": asdict(record), "messages": transcript_entries(messages)}
        path.write_text(json.dumps(body, default=str, indent=1), encoding="utf-8")
        self.prune()
        return path

    def prune(self, now: datetime | None = None) -> None:
        cutoff = ((now or _now()) - timedelta(days=self.keep_days)).date().isoformat()
        for day in self.dir.glob("????-??-??"):
            if day.is_dir() and day.name < cutoff:
                for f in day.glob("*.json"):
                    f.unlink(missing_ok=True)
                day.rmdir()


# --- wiring ----------------------------------------------------------------------------------


@dataclass
class RunState:
    checkpointer: Any
    store: Any
    threads: ThreadRegistry
    runs: RunLog
    pause: PauseFlag
    transcripts: Transcripts
    backend: str
    notes: list[str] = field(default_factory=list[str])
    wakeups: "WakeupStore | None" = None
    lessons: "LessonStore | None" = None


def checkpoint_backend(settings: Settings) -> str:
    if settings.state_backend != "auto":
        return settings.state_backend
    return "postgres" if settings.postgres_uri is not None else "memory"


def cosmos_client(settings: Settings, credential: Any | None = None) -> Any:
    """A CosmosClient for the agent's account, signed in with the managed identity (or
    DefaultAzureCredential on the PC). Data access is Entra-only: no keys."""
    from azure.cosmos import CosmosClient  # noqa: PLC0415

    if settings.cosmos_endpoint is None:
        raise StateError("OPSAGENT_COSMOS_ENDPOINT is not set")
    if credential is None:
        from opsagent_graph.sync.azure import credential as azure_credential  # noqa: PLC0415

        credential = azure_credential()
    return CosmosClient(str(settings.cosmos_endpoint), credential=credential)


def open_docs(settings: Settings, root: Path, client: Any | None = None) -> dict[str, DocStore]:
    """Registry, run and control containers: Cosmos when an endpoint is set, else files."""
    names = (THREADS, RUNS, CONTROL, WAKEUPS, GOALS, LESSONS)
    if settings.cosmos_endpoint is None:
        base = root / settings.state_dir
        return {n: FileDocs(base / n) for n in names}
    db = (client or cosmos_client(settings)).get_database_client(settings.cosmos_database)
    return {n: CosmosDocs(db.get_container_client(n)) for n in names}


def _postgres(settings: Settings, stack: ExitStack) -> tuple[Any, Any]:
    from langgraph.checkpoint.postgres import PostgresSaver  # noqa: PLC0415
    from langgraph.store.postgres import PostgresStore  # noqa: PLC0415
    from psycopg.rows import dict_row  # noqa: PLC0415
    from psycopg_pool import ConnectionPool  # noqa: PLC0415

    if settings.postgres_uri is None:
        raise StateError("OPSAGENT_STATE_BACKEND=postgres needs OPSAGENT_POSTGRES_URI")
    pool = stack.enter_context(
        ConnectionPool(
            settings.postgres_uri.get_secret_value(),
            max_size=8,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "connect_timeout": 5,
            },
            timeout=15,
        )
    )
    saver = PostgresSaver(cast(Any, pool))
    store = PostgresStore(cast(Any, pool))
    saver.setup()
    store.setup()
    return saver, store


def _cosmos(settings: Settings, stack: ExitStack, client: Any) -> tuple[Any, Any]:
    from langchain_azure_cosmosdb import CosmosDBSaverSync, CosmosDBStore  # noqa: PLC0415

    if settings.cosmos_endpoint is None:
        raise StateError("OPSAGENT_STATE_BACKEND=cosmos needs OPSAGENT_COSMOS_ENDPOINT")
    # The saver signs in with DefaultAzureCredential itself (AZURE_CLIENT_ID picks the
    # managed identity). Both find their containers with a read; infra/agent-lz creates
    # them, because Entra data access cannot create containers.
    saver = CosmosDBSaverSync(
        settings.cosmos_database, CHECKPOINTS, endpoint=str(settings.cosmos_endpoint)
    )
    stack.callback(saver.close)
    store = CosmosDBStore(client, database_name=settings.cosmos_database, container_name=STORE)
    store.setup()
    return saver, store


def open_state(
    settings: Settings, root: Path, stack: ExitStack, *, cosmos: Any | None = None
) -> RunState:
    """Checkpointer and store for the chosen backend, plus registry, run log, pause flag and
    transcripts. Refuses with :class:`AgentPausedError` while the agent is paused."""
    from langgraph.checkpoint.memory import InMemorySaver  # noqa: PLC0415
    from langgraph.store.memory import InMemoryStore  # noqa: PLC0415

    notes: list[str] = []
    client = cosmos
    if client is None and settings.cosmos_endpoint is not None:
        client = cosmos_client(settings)
    docs = open_docs(settings, root, client)
    pause = PauseFlag(docs[CONTROL])
    pause.check()
    backend = checkpoint_backend(settings)
    if backend == "postgres":
        checkpointer, store = _postgres(settings, stack)
    elif backend == "cosmos":
        checkpointer, store = _cosmos(settings, stack, client)
    else:
        checkpointer, store = InMemorySaver(), InMemoryStore()
        notes.append(
            "runs are kept in memory: set OPSAGENT_POSTGRES_URI or OPSAGENT_STATE_BACKEND=cosmos"
        )
    from opsagent_agent.learning import LessonStore  # noqa: PLC0415
    from opsagent_agent.wakeups import WakeupStore  # noqa: PLC0415

    return RunState(
        checkpointer=checkpointer,
        store=store,
        threads=ThreadRegistry(docs[THREADS], timedelta(minutes=settings.thread_lease_minutes)),
        runs=RunLog(docs[RUNS]),
        pause=pause,
        transcripts=Transcripts(root / settings.transcript_dir, settings.transcript_days),
        backend=backend,
        notes=notes,
        wakeups=WakeupStore(docs[WAKEUPS]),
        lessons=LessonStore(docs[LESSONS]),
    )


@dataclass
class TrackedRun:
    record: RunRecord
    messages: list[BaseMessage] = field(default_factory=list[BaseMessage])


@contextmanager
def track_run(
    state: RunState,
    *,
    run_id: str,
    thread_id: str,
    trigger: str,
    requester: str,
    kind: str,
    issue: int | None = None,
) -> Generator[TrackedRun]:
    """Lease the thread, record the run, and on exit write its outcome and transcript.
    The caller sets ``record.status`` (done or waiting), ``answer`` and ``messages``."""
    owner = f"{run_id}:{uuid.uuid4().hex[:6]}"
    state.threads.acquire(thread_id, owner)
    record = RunRecord(
        id=f"{run_id}-{uuid.uuid4().hex[:4]}",
        thread_id=thread_id,
        trigger=trigger,
        requester=requester,
        kind=kind,
        started_at=_iso(_now()),
        issue=issue,
    )
    tracked = TrackedRun(record)
    _safe(state.runs.save, record)
    try:
        yield tracked
        if record.status == "running":
            record.status = "done"
    except AgentPausedError as exc:
        record.status, record.error = "stopped", str(exc)
        raise
    except BaseException as exc:
        record.status, record.error = "failed", f"{type(exc).__name__}: {exc}"[:MAX_TEXT]
        raise
    finally:
        record.ended_at = _iso(_now())
        record.answer = _clip(record.answer)[:1000]
        if tracked.messages:
            path = _safe(state.transcripts.write, record, tracked.messages)
            record.transcript = str(path) if path else None
        _safe(state.runs.save, record)
        _safe(state.threads.release, thread_id, owner, record.status)


def _safe[T](fn: Callable[..., T], *args: Any) -> T | None:
    """Bookkeeping must not break a run: log and go on."""
    try:
        return fn(*args)
    except Exception as exc:
        log.warning("run state: %s failed: %s", getattr(fn, "__name__", fn), exc)
        return None
