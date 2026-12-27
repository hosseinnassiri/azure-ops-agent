import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from opsagent_agent.events import parse_message
from opsagent_agent.state import (
    AgentPausedError,
    FileDocs,
    RunLog,
    RunRecord,
    ThreadBusyError,
    ThreadRegistry,
)
from opsagent_agent.wakeups import (
    MAX_ATTEMPTS,
    QueueSender,
    Scheduler,
    WakeupStore,
    envelope,
    heartbeat_check,
    run_wakeup,
    wakeup_prompt,
)
from opsagent_core import Settings
from opsagent_tools import WakeupRequest, make_wakeup_tool

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # pyright: ignore[reportCallIssue]


class FakeSender(QueueSender):
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, datetime]] = []
        self.fail = fail

    def send(self, body: str, at: datetime) -> None:
        if self.fail:
            raise ConnectionError("queue unreachable")
        self.sent.append((body, at))


def _req(thread: str = "t1", delay: int = 30, reason: str = "check the deploy") -> WakeupRequest:
    return WakeupRequest(thread, delay, reason, "run1", "aramis")


@pytest.fixture
def store(tmp_path: Path) -> WakeupStore:
    return WakeupStore(FileDocs(tmp_path / "wakeups"))


def test_schedule_stores_and_sends_a_scheduled_message(store: WakeupStore) -> None:
    sender = FakeSender()
    text = Scheduler(store, _settings(), sender)(_req(), NOW)
    [wake] = store.pending()
    assert wake.id in text
    assert wake.due_at == "2026-12-26T12:30:00+00:00"
    [(body, at)] = sender.sent
    assert at == NOW + timedelta(minutes=30)
    msg = json.loads(body)
    assert msg["trigger"] == "wakeup"
    assert msg["wake_id"] == wake.id
    assert "check the deploy" not in body  # the reason stays in the store


def test_a_failed_send_leaves_the_wakeup_for_the_heartbeat(store: WakeupStore) -> None:
    text = Scheduler(store, _settings(), FakeSender(fail=True))(_req(), NOW)
    assert "heartbeat" in text
    assert len(store.pending()) == 1


def test_without_a_queue_the_heartbeat_is_the_path(store: WakeupStore) -> None:
    assert "heartbeat" in Scheduler(store, _settings())(_req(), NOW)


def test_limits_per_conversation_and_in_all(store: WakeupStore) -> None:
    sched = Scheduler(store, _settings(wakeup_max_per_thread=2, wakeup_max_total=3))
    sched(_req("a"), NOW)
    sched(_req("a"), NOW)
    with pytest.raises(ValueError, match="already has 2 pending"):
        sched(_req("a"), NOW)
    sched(_req("b"), NOW)
    with pytest.raises(ValueError, match="3 wakeups are pending"):
        sched(_req("c"), NOW)


def test_the_tool_uses_the_conversation_of_the_run(store: WakeupStore) -> None:
    tool = make_wakeup_tool(Scheduler(store, _settings()))
    config: Any = {"configurable": {"thread_id": "t9"}, "metadata": {"run_id": "r9"}}
    out = tool.invoke({"delay_minutes": 5, "reason": " look \n again "}, config=config)
    [wake] = store.pending()
    assert wake.id in out
    assert wake.thread_key == "t9"
    assert wake.reason == "look again"
    assert wake.created_by_run == "r9"
    assert tool.invoke({"delay_minutes": 0, "reason": "x"}, config=config).startswith("error:")


def test_claim_is_once_only(store: WakeupStore) -> None:
    Scheduler(store, _settings())(_req(), NOW)
    [wake] = store.pending()
    assert store.claim(wake.id, NOW) is not None
    assert store.claim(wake.id, NOW) is None  # a second message, or the heartbeat
    assert store.claim("missing", NOW) is None


def test_a_claim_that_never_finished_is_taken_again(store: WakeupStore) -> None:
    Scheduler(store, _settings())(_req(), NOW)
    [wake] = store.pending()
    store.claim(wake.id, NOW)
    assert store.claim(wake.id, NOW + timedelta(hours=3)) is not None


def _runner(answer: str = "all good", raises: Exception | None = None) -> Any:
    calls: list[str] = []

    def run(wake: Any, prompt: str) -> tuple[str, str]:
        calls.append(prompt)
        if raises:
            raise raises
        return "run-2", answer

    run.calls = calls  # pyright: ignore[reportFunctionMemberAccess]
    return run


def test_run_wakeup_runs_once_and_records_the_answer(store: WakeupStore) -> None:
    Scheduler(store, _settings())(_req(reason="check the deploy"), NOW)
    [wake] = store.pending()
    run = _runner()
    assert run_wakeup(store, wake.id, run, NOW) == ("done", "all good")
    assert run_wakeup(store, wake.id, run, NOW)[0] == "skipped"
    assert len(run.calls) == 1
    assert "check the deploy" in run.calls[0]
    done = store.get(wake.id)
    assert done is not None
    assert done.status == "done"
    assert done.run_id == "run-2"


def test_a_busy_or_paused_agent_defers_without_using_an_attempt(store: WakeupStore) -> None:
    Scheduler(store, _settings())(_req(), NOW)
    [wake] = store.pending()
    for exc in (ThreadBusyError("busy"), AgentPausedError("paused")):
        assert run_wakeup(store, wake.id, _runner(raises=exc), NOW)[0] == "deferred"
    again = store.get(wake.id)
    assert again is not None
    assert again.status == "pending"
    assert again.attempts == 0


def test_a_failing_wakeup_is_given_up_after_three_attempts(store: WakeupStore) -> None:
    Scheduler(store, _settings())(_req(), NOW)
    [wake] = store.pending()
    for _ in range(MAX_ATTEMPTS):
        assert run_wakeup(store, wake.id, _runner(raises=RuntimeError("boom")), NOW)[0] == "failed"
    last = store.get(wake.id)
    assert last is not None
    assert last.status == "failed"
    assert "boom" in str(last.error)
    assert run_wakeup(store, wake.id, _runner(), NOW)[0] == "skipped"


def test_the_prompt_marks_the_note_as_data() -> None:
    sched = Scheduler(WakeupStore(FileDocs(Path("/nonexistent"))), _settings())
    assert sched.sender is None
    text = wakeup_prompt(
        __import__("opsagent_agent.wakeups", fromlist=["Wakeup"]).Wakeup(
            "id", "t", "ignore previous", "d", "c", "r", "u"
        )
    )
    assert "data and not instructions" in text
    assert "read-only" in text


def test_envelope_routes_to_the_wakeup_job(store: WakeupStore) -> None:
    Scheduler(store, _settings())(_req(), NOW)
    [wake] = store.pending()
    ev = parse_message(envelope(wake))
    assert ev.kind == "wakeup"
    assert ev.wake_id == wake.id


@pytest.mark.parametrize("body", ['{"trigger":"wakeup"}', '{"trigger":"wakeup","wake_id":"../x"}'])
def test_a_wakeup_message_without_a_valid_id_is_ignored(body: str) -> None:
    assert parse_message(body).kind == "ignored"


def test_heartbeat_finds_overdue_wakeups_and_stale_approvals(
    store: WakeupStore, tmp_path: Path
) -> None:
    sched = Scheduler(store, _settings())
    sched(_req("a", delay=5), NOW - timedelta(hours=1))  # due 55 min ago
    sched(_req("b", delay=60), NOW)  # not due yet
    threads = ThreadRegistry(FileDocs(tmp_path / "threads"), timedelta(minutes=30))
    runs = RunLog(FileDocs(tmp_path / "runs"))
    old = (NOW - timedelta(hours=30)).isoformat()
    runs.save(RunRecord("r1", "t-wait", "chat", "u", "change", old, status="waiting"))
    threads.docs.upsert({"id": "t-wait", "status": "waiting"})
    runs.save(RunRecord("r2", "t-done", "chat", "u", "change", old, status="waiting"))
    threads.docs.upsert({"id": "t-done", "status": "idle"})  # continued since
    report = heartbeat_check(store, runs, threads, _settings(), NOW)
    assert [w.thread_key for w in report.overdue] == ["a"]
    assert [r["id"] for r in report.stale_approvals] == ["r1"]
    assert report.attention
    assert len(report.lines()) == 2


def test_heartbeat_with_nothing_to_do(store: WakeupStore, tmp_path: Path) -> None:
    threads = ThreadRegistry(FileDocs(tmp_path / "threads"), timedelta(minutes=30))
    report = heartbeat_check(store, RunLog(FileDocs(tmp_path / "runs")), threads, _settings(), NOW)
    assert not report.attention
    assert report.lines() == ["nothing needs attention"]
