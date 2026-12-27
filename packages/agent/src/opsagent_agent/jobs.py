"""Scheduled jobs (M5): one catalog, ``agent-config/jobs.yaml``, for every place the jobs run.

Locally, ``opsagent jobs serve`` runs the catalog on its crons while it is open. Once the
agent is hosted, each entry becomes an Azure Container Apps scheduled job in rg-opsagent
running the same ``opsagent jobs run <name>`` command, so moving to Azure changes where the
jobs run, not what they do.

Crons have five fields (minute hour day-of-month month day-of-week) and are in UTC, as in
Container Apps jobs. Fields take ``*``, numbers, ranges ``a-b``, lists ``a,b`` and steps
``*/n`` or ``a-b/n``; day-of-week is 0-6 with 0 = Sunday (7 is Sunday too). When both
day-of-month and day-of-week are restricted, either may match (standard cron).
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast

import yaml

FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12), ("weekday", 0, 7))
MAX_LOOKBACK = timedelta(days=8)
CATALOG = Path("agent-config") / "jobs.yaml"


class CronError(ValueError):
    """A cron expression or the job catalog is invalid."""


def _field(text: str, lo: int, hi: int) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        rng, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if step < 1:
            raise CronError(f"bad step in {text!r}")
        if rng == "*":
            start, end = lo, hi
        elif "-" in rng:
            a, b = rng.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = int(rng)
            end = hi if step_text else start
        if not lo <= start <= end <= hi:
            raise CronError(f"{text!r} is outside {lo}-{hi}")
        values.update(range(start, end + 1, step))
    return frozenset(values)


@dataclass(frozen=True)
class Cron:
    expr: str
    minute: frozenset[int]
    hour: frozenset[int]
    day: frozenset[int]
    month: frozenset[int]
    weekday: frozenset[int]
    any_day: bool
    any_weekday: bool

    @classmethod
    def parse(cls, expr: str) -> "Cron":
        parts = expr.split()
        if len(parts) != len(FIELDS):
            raise CronError(f"cron {expr!r} needs 5 fields")
        try:
            sets = [_field(p, lo, hi) for p, (_, lo, hi) in zip(parts, FIELDS, strict=True)]
        except ValueError as exc:
            raise CronError(f"cron {expr!r}: {exc}") from exc
        minute, hour, day, month, weekday = sets
        return cls(
            expr,
            minute=minute,
            hour=hour,
            day=day,
            month=month,
            weekday=frozenset(d % 7 for d in weekday),
            any_day=parts[2] == "*",
            any_weekday=parts[4] == "*",
        )

    def matches(self, t: datetime) -> bool:
        t = t.astimezone(UTC)
        if t.minute not in self.minute or t.hour not in self.hour or t.month not in self.month:
            return False
        day_ok = t.day in self.day
        weekday_ok = (t.isoweekday() % 7) in self.weekday
        if self.any_day or self.any_weekday:
            return day_ok and weekday_ok
        return day_ok or weekday_ok

    def previous(self, before: datetime) -> datetime | None:
        """The latest matching minute strictly before ``before`` (within 8 days)."""
        t = before.astimezone(UTC).replace(second=0, microsecond=0)
        if t == before:
            t -= timedelta(minutes=1)
        stop = t - MAX_LOOKBACK
        while t > stop:
            if self.matches(t):
                return t
            t -= timedelta(minutes=1)
        return None


EVENTS = ("resource-change", "alert", "wakeup", "command")
"""Event kinds a job can run on (opsagent_agent.events): a change made outside the pipeline
in a workload resource group, a fired Azure Monitor alert, a wakeup the agent scheduled, or a
command a person gave in a GitHub comment."""


@dataclass(frozen=True)
class Job:
    name: str
    cron: Cron | None = None
    event: str | None = None
    """Event kind that also starts the job (``EVENTS``)."""
    timeout_minutes: int = 60
    catch_up: bool = False
    """Run once at start when a scheduled run was missed (the PC was off). Local only:
    Container Apps jobs never miss a run."""
    description: str = ""

    def command(self, args: Sequence[str] = ()) -> list[str]:
        return ["opsagent", "jobs", "run", self.name, *args]


def load_jobs(path: Path) -> list[Job]:
    raw = cast(Mapping[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    out: list[Job] = []
    for item in cast(list[Mapping[str, Any]], raw.get("jobs") or []):
        name = str(item.get("name") or "")
        if not name:
            raise CronError(f"{path}: every job needs a name")
        cron = str(item.get("cron") or "")
        on = str(item.get("event") or "") or None
        if not cron and not on:
            raise CronError(f"{path}: job {name} needs a cron, an event or both")
        if on is not None and on not in EVENTS:
            raise CronError(f"{path}: job {name}: unknown event {on!r} (known: {EVENTS})")
        out.append(
            Job(
                name=name,
                cron=Cron.parse(cron) if cron else None,
                event=on,
                timeout_minutes=int(item.get("timeout_minutes", 60)),
                catch_up=bool(item.get("catch_up", False)),
                description=str(item.get("description") or "").strip(),
            )
        )
    names = [j.name for j in out]
    if len(names) != len(set(names)):
        raise CronError(f"{path}: duplicate job names {names}")
    return out


def due(job: Job, now: datetime, last_start: datetime | None) -> bool:
    """True when the job's cron matches this minute, or (catch_up) a scheduled run since
    its last start was missed."""
    if job.cron is None:
        return False
    if job.cron.matches(now) and (
        last_start is None or last_start < now.replace(second=0, microsecond=0)
    ):
        return True
    if not job.catch_up:
        return False
    prev = job.cron.previous(now)
    return prev is not None and (last_start is None or last_start < prev)


class Process(Protocol):
    def poll(self) -> int | None: ...
    def kill(self) -> None: ...


Launch = Callable[[Job, Path, Sequence[str]], Process]
"""Start a job: ``launch(job, log_path, args)`` returns the running process."""


@dataclass
class _Running:
    proc: Process
    started: datetime


@dataclass
class Scheduler:
    """Runs a job catalog on its crons and on request (events), one tick at a time
    (``opsagent jobs serve``).

    A job never runs twice at once: a run still going at its next slot skips that slot, and
    requested runs wait their turn. Last starts are kept in ``state_path``, so a restart
    neither repeats nor (for catch_up jobs) forgets a run. A job seen for the first time is
    not caught up: the first ``jobs serve`` does not start a nightly scan mid-day."""

    jobs: list[Job]
    state_path: Path
    log_dir: Path
    launch: Launch
    log: Callable[[str], None] = print
    running: dict[str, _Running] = field(default_factory=lambda: {})
    last_start: dict[str, datetime] = field(default_factory=lambda: {})
    requested: list[tuple[str, tuple[str, ...]]] = field(default_factory=lambda: [])

    def __post_init__(self) -> None:
        if self.state_path.exists():
            raw = cast(dict[str, str], json.loads(self.state_path.read_text(encoding="utf-8")))
            self.last_start = {k: datetime.fromisoformat(v) for k, v in raw.items()}

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        data = {k: v.isoformat() for k, v in self.last_start.items()}
        self.state_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def request(self, name: str, args: Sequence[str] = ()) -> None:
        """Run a job as soon as it is free (an event). The same request twice is one run."""
        if not any(j.name == name for j in self.jobs):
            raise CronError(f"unknown job {name!r}")
        item = (name, tuple(args))
        if item not in self.requested:
            self.requested.append(item)

    @property
    def idle(self) -> bool:
        return not self.running and not self.requested

    def _start(self, job: Job, now: datetime, args: Sequence[str]) -> None:
        log_path = self.log_dir / f"{job.name}-{now:%Y%m%d}.log"
        why = f" {' '.join(args)}" if args else ""
        self.log(f"{job.name}{why}: starting, log {log_path}")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.running[job.name] = _Running(self.launch(job, log_path, args), now)

    def _reap(self, job: Job, now: datetime) -> bool:
        """Clear a finished or timed-out run. True while the job is still running."""
        run = self.running.get(job.name)
        if run is None:
            return False
        code = run.proc.poll()
        if code is not None:
            del self.running[job.name]
            self.log(f"{job.name}: finished, exit code {code}")
            return False
        if now - run.started >= timedelta(minutes=job.timeout_minutes):
            run.proc.kill()
            del self.running[job.name]
            self.log(f"{job.name}: stopped after {job.timeout_minutes} min (timeout)")
            return False
        return True

    def tick(self, now: datetime) -> None:
        now = now.astimezone(UTC)
        changed = False
        for job in self.jobs:
            if self._reap(job, now):
                continue
            asked = next((r for r in self.requested if r[0] == job.name), None)
            if asked is not None:
                self.requested.remove(asked)
                self._start(job, now, asked[1])
                if job.cron is None:
                    continue
                # an event run counts as this slot's run
                self.last_start[job.name] = now
                changed = True
                continue
            if job.cron is None:
                continue
            if job.name not in self.last_start:
                self.last_start[job.name] = now
                changed = True
                if not job.cron.matches(now):
                    continue
                self.last_start[job.name] = now - timedelta(minutes=1)
            if not due(job, now, self.last_start[job.name]):
                continue
            self._start(job, now, ())
            self.last_start[job.name] = now
            changed = True
        if changed:
            self._save()

    def stop(self) -> None:
        for name, run in self.running.items():
            run.proc.kill()
            self.log(f"{name}: stopped (scheduler exiting)")
        self.running.clear()
