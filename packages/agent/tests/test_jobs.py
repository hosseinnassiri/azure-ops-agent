from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from opsagent_agent.jobs import CATALOG, Cron, CronError, Job, Scheduler, due, load_jobs

REPO = Path(__file__).resolve().parents[3]


def t(day: int, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=UTC)  # 2026-12-07 is a Monday


def test_catalog_parses_and_names_known_jobs() -> None:
    jobs = {j.name: j for j in load_jobs(REPO / CATALOG)}
    assert set(jobs) == {
        "drift-nightly",
        "drift-check",
        "alert-triage",
        "wakeup",
        "heartbeat",
        "command",
        "goal-review",
        "learning",
    }
    assert jobs["drift-nightly"].catch_up
    cron = jobs["alert-triage"].cron
    assert cron is not None
    assert cron.matches(t(7, 13, 0))
    assert jobs["alert-triage"].event == "alert"
    assert jobs["drift-check"].cron is None
    assert jobs["drift-check"].event == "resource-change"
    assert jobs["drift-nightly"].command() == ["opsagent", "jobs", "run", "drift-nightly"]
    assert jobs["drift-check"].command(["--target", "pilot/dev"])[-2:] == ["--target", "pilot/dev"]


@pytest.mark.parametrize(
    ("expr", "when", "expected"),
    [
        ("*/10 * * * *", t(7, 3, 20), True),
        ("*/10 * * * *", t(7, 3, 21), False),
        ("0 7 * * *", t(7, 7, 0), True),
        ("0 7 * * *", t(7, 8, 0), False),
        ("0 7 * * 1-5", t(7, 7, 0), True),  # Monday
        ("0 7 * * 0", t(6, 7, 0), True),  # Sunday
        ("0 7 * * 7", t(6, 7, 0), True),  # 7 is Sunday too
        ("0 7 * * 6,0", t(7, 7, 0), False),
        ("0 7 1 * 1", t(7, 7, 0), True),  # day-of-month OR day-of-week when both set
        ("0 7 1 * 2", t(7, 7, 0), False),
        ("15-45/15 * * * *", t(7, 0, 30), True),
        ("5/20 * * * *", t(7, 0, 45), True),
    ],
)
def test_cron_matches(expr: str, when: datetime, expected: bool) -> None:
    assert Cron.parse(expr).matches(when) is expected


@pytest.mark.parametrize(
    "expr", ["* * * *", "60 * * * *", "*/0 * * * *", "a * * * *", "5-1 * * * *"]
)
def test_bad_cron_is_rejected(expr: str) -> None:
    with pytest.raises(CronError):
        Cron.parse(expr)


def test_previous_and_catch_up() -> None:
    cron = Cron.parse("0 7 * * *")
    nightly = Job("drift-nightly", cron, catch_up=True)
    assert cron.previous(t(7, 9, 30)) == t(7, 7, 0)
    assert cron.previous(t(7, 7, 0)) == t(6, 7, 0)
    assert due(nightly, t(7, 9, 30), last_start=t(6, 7, 0, 5))  # missed this morning's run
    assert not due(nightly, t(7, 9, 30), last_start=t(7, 7, 0, 5))
    triage = Job("alert-triage", Cron.parse("*/10 * * * *"))
    assert not due(triage, t(7, 9, 35), last_start=t(7, 9, 0))  # no catch-up
    assert due(triage, t(7, 9, 40, 1), last_start=t(7, 9, 30, 1))
    assert not due(triage, t(7, 9, 40, 30), last_start=t(7, 9, 40, 1))  # same slot


class FakeProc:
    def __init__(self) -> None:
        self.code: int | None = None
        self.killed = False

    def poll(self) -> int | None:
        return self.code

    def kill(self) -> None:
        self.killed = True


def make(tmp_path: Path, jobs: list[Job]) -> tuple[Scheduler, list[tuple[str, FakeProc]]]:
    started: list[tuple[str, FakeProc]] = []

    def launch(job: Job, _log: Path, args: Sequence[str]) -> FakeProc:
        proc = FakeProc()
        started.append((" ".join([job.name, *args]), proc))
        return proc

    sched = Scheduler(jobs, tmp_path / "state.json", tmp_path / "logs", launch, log=lambda _m: None)
    return sched, started


def test_scheduler_runs_on_cron_and_never_overlaps(tmp_path: Path) -> None:
    triage = Job("alert-triage", Cron.parse("*/10 * * * *"), timeout_minutes=15)
    sched, started = make(tmp_path, [triage])
    sched.tick(t(7, 9, 5, 1))
    assert started == []
    sched.tick(t(7, 9, 10, 1))
    sched.tick(t(7, 9, 10, 40))
    assert len(started) == 1
    sched.tick(t(7, 9, 20, 1))  # still running: slot skipped
    assert len(started) == 1
    sched.tick(t(7, 9, 25, 1))  # 15 min timeout
    assert started[0][1].killed
    sched.tick(t(7, 9, 30, 1))
    assert len(started) == 2
    started[1][1].code = 0
    sched.tick(t(7, 9, 40, 1))
    assert len(started) == 3


def test_scheduler_catches_up_after_restart_but_not_on_first_start(tmp_path: Path) -> None:
    nightly = Job("drift-nightly", Cron.parse("0 7 * * *"), catch_up=True)
    sched, started = make(tmp_path, [nightly])
    sched.tick(t(7, 12, 0, 1))  # first ever start, midday: no scan
    assert started == []
    sched.tick(t(8, 7, 0, 1))
    assert len(started) == 1
    started[0][1].code = 0
    sched.tick(t(8, 7, 1, 1))
    # PC off on the 9th at 07:00; scheduler restarted at 10:00 catches up once
    again, started2 = make(tmp_path, [nightly])
    again.tick(t(9, 10, 0, 1))
    assert len(started2) == 1
    started2[0][1].code = 0
    again.tick(t(9, 10, 1, 1))
    assert len(started2) == 1


def test_first_start_on_a_slot_runs(tmp_path: Path) -> None:
    triage = Job("alert-triage", Cron.parse("*/10 * * * *"))
    sched, started = make(tmp_path, [triage])
    sched.tick(t(7, 9, 10, 1))
    assert len(started) == 1


def test_stop_kills_running_jobs(tmp_path: Path) -> None:
    triage = Job("alert-triage", Cron.parse("* * * * *"))
    sched, started = make(tmp_path, [triage])
    sched.tick(t(7, 9, 10, 1))
    sched.stop()
    assert started[0][1].killed


def test_catalog_errors(tmp_path: Path) -> None:
    bad = tmp_path / "jobs.yaml"
    bad.write_text(
        "jobs:\n  - name: a\n    cron: '* * * * *'\n  - name: a\n    cron: '* * * * *'\n"
    )
    with pytest.raises(CronError, match="duplicate"):
        load_jobs(bad)
    bad.write_text("jobs:\n  - cron: '* * * * *'\n")
    with pytest.raises(CronError, match="name"):
        load_jobs(bad)
    bad.write_text("jobs:\n  - name: a\n")
    with pytest.raises(CronError, match="needs a cron"):
        load_jobs(bad)
    bad.write_text("jobs:\n  - name: a\n    event: tuesday\n")
    with pytest.raises(CronError, match="unknown event"):
        load_jobs(bad)


def test_requested_runs_wait_their_turn_and_dedupe(tmp_path: Path) -> None:
    check = Job("drift-check", event="resource-change")
    triage = Job("alert-triage", Cron.parse("0 * * * *"), event="alert")
    sched, started = make(tmp_path, [check, triage])
    sched.request("drift-check", ["--target", "pilot/dev"])
    sched.request("drift-check", ["--target", "pilot/dev"])  # same: one run
    sched.request("drift-check", ["--target", "pilot/test"])
    sched.request("alert-triage")
    assert not sched.idle
    sched.tick(t(7, 9, 5, 1))
    assert [n for n, _ in started] == ["drift-check --target pilot/dev", "alert-triage"]
    sched.tick(t(7, 9, 6, 1))  # pilot/test waits: drift-check is still running
    assert len(started) == 2
    started[0][1].code = 0
    started[1][1].code = 0
    sched.tick(t(7, 9, 7, 1))
    assert started[-1][0] == "drift-check --target pilot/test"
    started[-1][1].code = 0
    sched.tick(t(7, 9, 8, 1))
    assert sched.idle
    with pytest.raises(CronError):
        sched.request("nope")
