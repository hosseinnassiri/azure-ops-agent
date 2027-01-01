"""Durable run state (M10 slice 1): document stores, thread leases, run records, the pause
flag and its middleware, transcripts and backend selection. Offline: Cosmos DB is a fake
container that behaves like azure-cosmos (etags, 404, 409, 412)."""

import json
import uuid
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from azure.core import MatchConditions
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from opsagent_agent import create_orchestrator, load_agent_config
from opsagent_agent.state import (
    CONTROL,
    GOALS,
    LESSONS,
    RUNS,
    THREADS,
    WAKEUPS,
    AgentPausedError,
    ConflictError,
    CosmosDocs,
    FileDocs,
    PauseFlag,
    PauseMiddleware,
    RunLog,
    RunState,
    ThreadBusyError,
    ThreadRegistry,
    Transcripts,
    checkpoint_backend,
    open_docs,
    open_state,
    track_run,
    transcript_entries,
)
from opsagent_core import Settings

REPO = Path(__file__).resolve().parents[3]


def _settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # pyright: ignore[reportCallIssue]


class FakeContainer:
    """Enough of azure.cosmos.ContainerProxy for CosmosDocs."""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def _stamp(self, doc: dict[str, Any]) -> dict[str, Any]:
        stored = {**doc, "_etag": uuid.uuid4().hex, "_ts": 1}
        self.items[str(doc["id"])] = stored
        return dict(stored)

    def read_item(self, item: str, partition_key: str) -> dict[str, Any]:
        assert item == partition_key  # containers are partitioned on /id
        if item not in self.items:
            raise CosmosResourceNotFoundError(message="nope")
        return dict(self.items[item])

    def create_item(self, body: dict[str, Any]) -> dict[str, Any]:
        if str(body["id"]) in self.items:
            raise CosmosResourceExistsError(message="exists")
        return self._stamp(body)

    def replace_item(
        self, item: str, body: dict[str, Any], *, etag: str, match_condition: MatchConditions
    ) -> dict[str, Any]:
        assert match_condition == MatchConditions.IfNotModified
        if item not in self.items or self.items[item]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(message="412")
        return self._stamp(body)

    def upsert_item(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._stamp(body)

    def query_items(
        self, query: str, parameters: list[dict[str, Any]], enable_cross_partition_query: bool
    ) -> list[dict[str, Any]]:
        assert enable_cross_partition_query
        field = query.split("ORDER BY c.")[1].split(maxsplit=1)[0]
        n = int(parameters[0]["value"])
        docs = sorted(self.items.values(), key=lambda d: str(d.get(field)), reverse=True)
        return [dict(d) for d in docs[:n]]


class FakeCosmos:
    """CosmosClient -> database -> containers."""

    def __init__(self) -> None:
        self.containers: dict[str, FakeContainer] = {}
        self.database: str | None = None

    def get_database_client(self, name: str) -> "FakeCosmos":
        self.database = name
        return self

    def get_container_client(self, name: str) -> FakeContainer:
        return self.containers.setdefault(name, FakeContainer())


@pytest.fixture(params=["file", "cosmos"])
def docs(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    if request.param == "file":
        return FileDocs(tmp_path / "docs")
    return CosmosDocs(FakeContainer())


def test_docs_create_replace_and_conflicts(docs: Any) -> None:
    assert docs.read("a") is None
    etag = docs.write({"id": "a", "n": 1}, None)
    with pytest.raises(ConflictError):
        docs.write({"id": "a", "n": 2}, None)  # create, but it exists
    doc, current = docs.read("a")
    assert doc == {"id": "a", "n": 1}
    assert current == etag
    docs.write({"id": "a", "n": 2}, etag)
    with pytest.raises(ConflictError):
        docs.write({"id": "a", "n": 3}, etag)  # stale etag
    assert docs.read("a")[0]["n"] == 2


def test_docs_recent_is_newest_first(docs: Any) -> None:
    for i, when in enumerate(["2026-12-01", "2026-12-03", "2026-12-02"]):
        docs.upsert({"id": f"r{i}", "started_at": when})
    assert [d["id"] for d in docs.recent(2, "started_at")] == ["r1", "r2"]


def test_cosmos_recent_refuses_a_non_identifier() -> None:
    with pytest.raises(ValueError, match="bad field"):
        CosmosDocs(FakeContainer()).recent(1, "x; DROP")


def test_lease_blocks_a_second_run_until_released_or_expired(docs: Any) -> None:
    reg = ThreadRegistry(docs, timedelta(minutes=10))
    now = datetime(2026, 12, 20, 12, tzinfo=UTC)
    reg.acquire("issue:7", "run-a", now)
    with pytest.raises(ThreadBusyError, match="run-a"):
        reg.acquire("issue:7", "run-b", now + timedelta(minutes=5))
    reg.acquire("issue:7", "run-a", now + timedelta(minutes=5))  # the holder may renew
    reg.acquire("issue:7", "run-b", now + timedelta(minutes=16))  # run-a's lease ran out
    reg.release("issue:7", "run-a", "done")  # not the holder any more: no change
    assert reg.get("issue:7")["lease_owner"] == "run-b"  # pyright: ignore[reportOptionalSubscript]
    reg.release("issue:7", "run-b", "waiting")
    thread = reg.get("issue:7")
    assert thread is not None
    assert thread["lease_owner"] is None
    assert thread["status"] == "waiting"
    assert thread["last_run_id"] == "run-b"


def test_pause_flag_caches_and_clears(docs: Any) -> None:
    flag = PauseFlag(docs, cache_seconds=60)
    flag.check()
    other = PauseFlag(docs)  # another process sets the flag
    other.pause("bad deploy", "aramis")
    flag.check()  # still the cached "not paused"
    with pytest.raises(AgentPausedError, match="bad deploy"):
        PauseFlag(docs).check()
    assert flag.state(fresh=True) is not None
    other.resume("aramis")
    assert PauseFlag(docs).state() is None


class ToolFake(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


def _agent(paused: list[bool], calls: list[str]) -> Any:
    @tool
    def list_resources(query: str) -> str:
        """List resources."""
        calls.append(query)
        paused[0] = True  # someone runs `opsagent pause` while the tool runs
        return "3 resources"

    @tool
    def delete_resource(resource_id: str) -> str:
        """Delete a resource."""
        calls.append(resource_id)
        return "deleted"

    model = ToolFake(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[{"name": "list_resources", "args": {"query": "q"}, "id": "c1"}],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "delete_resource", "args": {"resource_id": "x"}, "id": "c2"}
                    ],
                ),
                AIMessage(content="all done"),
            ]
        )
    )
    flag = {"paused": True, "reason": "test", "by": "aramis", "at": "now"}
    tools = [list_resources, delete_resource]
    return create_orchestrator(
        load_agent_config(REPO / "agent-config"),
        _settings(),
        model_for=lambda _r: model,
        tools=tools,
        tool_registry={t.name: t for t in tools},
        checkpointer=InMemorySaver(),
        middleware=[PauseMiddleware(lambda: flag if paused[0] else None)],
    )


def test_pause_middleware_stops_a_running_agent_at_its_next_call() -> None:
    calls: list[str] = []
    graph = _agent([False], calls)
    out = graph.invoke(
        {"messages": [{"role": "user", "content": "clean up"}]},
        {"configurable": {"thread_id": "t"}},
    )
    assert calls == ["q"]  # the delete never ran
    last = out["messages"][-1]
    assert isinstance(last, AIMessage)
    assert str(last.content).startswith("paused: the agent was paused by aramis")


def test_pause_middleware_stops_a_tool_call() -> None:
    mw = PauseMiddleware(lambda: {"paused": True, "by": "x"})
    req: Any = type("R", (), {"tool_call": {"name": "delete_resource", "id": "c9"}})()
    msg = mw.wrap_tool_call(req, lambda _r: pytest.fail("tool ran"))
    assert isinstance(msg, ToolMessage)
    assert msg.status == "error"
    assert "did not run" in str(msg.content)


def test_pause_middleware_ignores_an_unreachable_store() -> None:
    def boom() -> None:
        raise RuntimeError("cosmos down")

    mw = PauseMiddleware(boom)
    req: Any = type("R", (), {"tool_call": {"name": "t", "id": "c"}})()
    assert mw.wrap_tool_call(req, lambda _r: "ran") == "ran"  # pyright: ignore[reportArgumentType]


def _state(tmp_path: Path, docs: dict[str, Any] | None = None) -> RunState:
    d = docs or {n: FileDocs(tmp_path / n) for n in (THREADS, RUNS, CONTROL)}
    return RunState(
        checkpointer=InMemorySaver(),
        store=None,
        threads=ThreadRegistry(d[THREADS], timedelta(minutes=10)),
        runs=RunLog(d[RUNS]),
        pause=PauseFlag(d[CONTROL]),
        transcripts=Transcripts(tmp_path / "transcripts", 30),
        backend="memory",
    )


def test_track_run_records_outcome_transcript_and_frees_the_thread(tmp_path: Path) -> None:
    state = _state(tmp_path)
    with track_run(
        state, run_id="r1", thread_id="chat:1", trigger="chat", requester="aramis", kind="qa"
    ) as run:
        with (
            pytest.raises(ThreadBusyError),  # a second run on the same thread
            track_run(
                state, run_id="r2", thread_id="chat:1", trigger="event", requester="x", kind="qa"
            ),
        ):
            pass
        run.record.status = "waiting"
        run.record.answer = "needs approval"
        run.messages = [HumanMessage("deploy prd"), AIMessage("needs approval")]
    (record,) = [r for r in state.runs.recent() if r["status"] != "running"]
    assert record["thread_id"] == "chat:1"
    assert record["status"] == "waiting"
    assert record["ended_at"]
    body = json.loads(Path(record["transcript"]).read_text(encoding="utf-8"))
    assert [m["role"] for m in body["messages"]] == ["human", "ai"]
    thread = state.threads.get("chat:1")
    assert thread is not None
    assert thread["lease_owner"] is None
    assert thread["status"] == "waiting"
    # The thread is free again for the next run.
    with track_run(
        state, run_id="r3", thread_id="chat:1", trigger="continue", requester="a", kind="qa"
    ):
        pass


def test_track_run_records_a_failure(tmp_path: Path) -> None:
    state = _state(tmp_path)
    with (
        pytest.raises(RuntimeError),
        track_run(state, run_id="r1", thread_id="t", trigger="chat", requester="a", kind="qa"),
    ):
        raise RuntimeError("model down")
    (record,) = state.runs.recent()
    assert record["status"] == "failed"
    assert "model down" in record["error"]


def test_track_run_survives_a_broken_run_log(tmp_path: Path) -> None:
    state = _state(tmp_path)

    class Broken:
        def save(self, record: Any) -> None:
            raise RuntimeError("cosmos 503")

    state.runs = Broken()  # pyright: ignore[reportAttributeAccessIssue]
    with track_run(state, run_id="r", thread_id="t", trigger="chat", requester="a", kind="qa"):
        pass


def test_transcripts_clip_and_prune(tmp_path: Path) -> None:
    msgs = [
        AIMessage(content="", tool_calls=[{"name": "q", "args": {"k": "x" * 5000}, "id": "1"}]),
        ToolMessage(content="y" * 5000, tool_call_id="1", name="q"),
    ]
    entries = transcript_entries(msgs)
    assert entries[0]["tool_calls"][0]["name"] == "q"
    assert len(entries[0]["tool_calls"][0]["args"]) < 4100
    assert entries[1]["tool"] == "q"
    t = Transcripts(tmp_path, keep_days=30)
    old = tmp_path / "2026-10-01"
    old.mkdir()
    (old / "r.json").write_text("{}", encoding="utf-8")
    (tmp_path / "2026-12-19").mkdir()
    t.prune(now=datetime(2026, 12, 20, tzinfo=UTC))
    assert not old.exists()
    assert (tmp_path / "2026-12-19").exists()


def test_backend_selection() -> None:
    assert checkpoint_backend(_settings()) == "memory"
    assert checkpoint_backend(_settings(postgres_uri="postgresql://x")) == "postgres"
    assert checkpoint_backend(_settings(state_backend="cosmos")) == "cosmos"


def test_open_state_uses_files_without_cosmos_and_refuses_when_paused(tmp_path: Path) -> None:
    settings = _settings()
    with ExitStack() as stack:
        state = open_state(settings, tmp_path, stack)
    assert state.backend == "memory"
    assert state.notes
    state.pause.pause("maintenance", "aramis")
    assert (tmp_path / ".opsagent/state/control/pause.json").is_file()
    with ExitStack() as stack, pytest.raises(AgentPausedError, match="maintenance"):
        open_state(settings, tmp_path, stack)


def test_open_docs_uses_cosmos_containers_when_an_endpoint_is_set(tmp_path: Path) -> None:
    fake = FakeCosmos()
    settings = _settings(cosmos_endpoint="https://cosmos-opsagent.documents.azure.com:443/")
    docs = open_docs(settings, tmp_path, fake)
    assert fake.database == "opsagent"
    assert set(fake.containers) == {THREADS, RUNS, CONTROL, WAKEUPS, GOALS, LESSONS}
    PauseFlag(docs[CONTROL]).pause("x", "y")
    assert fake.containers[CONTROL].items["pause"]["paused"] is True
    assert not (tmp_path / ".opsagent").exists()


def test_open_state_cosmos_backend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    made: dict[str, Any] = {}

    class Saver:
        def __init__(self, database: str, container: str, *, endpoint: str) -> None:
            made["saver"] = (database, container, endpoint)

        def close(self) -> None:
            made["closed"] = True

    class Store:
        def __init__(self, conn: Any, *, database_name: str, container_name: str) -> None:
            made["store"] = (conn, database_name, container_name)

        def setup(self) -> None:
            made["setup"] = True

    import langchain_azure_cosmosdb  # noqa: PLC0415

    monkeypatch.setattr(langchain_azure_cosmosdb, "CosmosDBSaverSync", Saver)
    monkeypatch.setattr(langchain_azure_cosmosdb, "CosmosDBStore", Store)
    fake = FakeCosmos()
    endpoint = "https://cosmos-opsagent.documents.azure.com/"
    settings = _settings(state_backend="cosmos", cosmos_endpoint=endpoint)
    with ExitStack() as stack:
        state = open_state(settings, tmp_path, stack, cosmos=fake)
        assert state.backend == "cosmos"
    assert made["saver"] == ("opsagent", "checkpoints", endpoint)
    assert made["store"] == (fake, "opsagent", "store")
    assert made["setup"]
    assert made["closed"]


def test_cosmos_backend_needs_an_endpoint(tmp_path: Path) -> None:
    from opsagent_agent.state import StateError  # noqa: PLC0415

    with ExitStack() as stack, pytest.raises(StateError, match="COSMOS_ENDPOINT"):
        open_state(_settings(state_backend="cosmos"), tmp_path, stack)
