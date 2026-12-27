"""Goals (M10 slice 4): targets the agent works toward over days, measured by code.

``agent-config/goals.yaml`` lists the goals. ``measure`` computes each metric from the source
systems (GitHub issues, Resource Graph) and never from anything the agent wrote or can edit:
the agent has no tool that closes, edits or labels an issue (opsagent.authz denies it in the
shell too), and its pull requests cannot touch goals.yaml. A measurement and a small state
document per goal live in the ``goals`` container. ``review`` turns a measurement into one of
three outcomes (met, watching, handed to a person) and counts reviews without progress, so a
goal the agent cannot move is escalated instead of retried forever.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

import yaml

from opsagent_agent.state import ConflictError, DocStore

log = logging.getLogger(__name__)

KINDS = ("finding_age_hours", "noncompliant", "untriaged_alerts", "cost", "avm_freshness")
OPS = ("<=", "==")
MAY = ("fix-run", "open-issue", "schedule-wakeup", "escalate")
UNMEASURED = ("cost", "avm_freshness")
"""Metric kinds with no source yet: reported as not measured, never met or missed."""


class GoalError(ValueError):
    """goals.yaml is not valid."""


@dataclass(frozen=True)
class Goal:
    id: str
    title: str
    owner: str
    kind: str
    params: Mapping[str, Any]
    op: str
    value: float
    unit: str
    may: tuple[str, ...]


def load_goals(root: Path) -> list[Goal]:
    path = root / "agent-config" / "goals.yaml"
    try:
        raw = cast(dict[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except (OSError, yaml.YAMLError) as exc:
        raise GoalError(f"cannot read {path}: {exc}") from exc
    goals: list[Goal] = []
    seen: set[str] = set()
    for entry in cast(list[Any], raw.get("goals") or []):
        goal = _goal(cast(Mapping[str, Any], entry))
        if goal.id in seen:
            raise GoalError(f"duplicate goal id {goal.id!r}")
        seen.add(goal.id)
        goals.append(goal)
    if not goals:
        raise GoalError("goals.yaml has no goals")
    return goals


def _goal(entry: Mapping[str, Any]) -> Goal:
    gid = str(entry.get("id") or "")
    if not gid or not gid.replace("-", "").isalnum() or gid != gid.lower():
        raise GoalError(f"goal id {gid!r} must be lower-case letters, digits and dashes")
    metric = cast(Mapping[str, Any], entry.get("metric") or {})
    target = cast(Mapping[str, Any], entry.get("target") or {})
    kind = str(metric.get("kind") or "")
    if kind not in KINDS:
        raise GoalError(f"goal {gid}: metric kind {kind!r} is not one of {', '.join(KINDS)}")
    op = str(target.get("op") or "")
    value = target.get("value")
    if op not in OPS or isinstance(value, bool) or not isinstance(value, int | float):
        raise GoalError(f"goal {gid}: target needs op ({' or '.join(OPS)}) and a number")
    may = tuple(str(m) for m in cast(list[Any], entry.get("may") or []))
    if any(m not in MAY for m in may):
        raise GoalError(f"goal {gid}: may must be from {', '.join(MAY)}")
    owner = str(entry.get("owner") or "")
    if not owner:
        raise GoalError(f"goal {gid}: needs an owner")
    return Goal(
        id=gid,
        title=str(entry.get("title") or gid),
        owner=owner,
        kind=kind,
        params={k: v for k, v in metric.items() if k != "kind"},
        op=op,
        value=float(value),
        unit=str(target.get("unit") or ""),
        may=may,
    )


@dataclass(frozen=True)
class Finding:
    """What the metrics need to know about an open finding issue."""

    number: int
    kind: str
    environment: str
    created_at: datetime
    triaged: bool = False


class Sources(Protocol):
    """Where the numbers come from (GitHub issues and Resource Graph in production)."""

    def open_findings(self) -> list[Finding]: ...

    def noncompliant(self) -> int: ...


@dataclass
class Measurement:
    goal: str
    at: str
    value: float | None
    ok: bool | None
    """True met, False missed, None not measured."""
    detail: str
    id: str = ""


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds")


def meets(goal: Goal, value: float) -> bool:
    return value <= goal.value if goal.op == "<=" else value == goal.value


def measure(goal: Goal, sources: Sources, now: datetime | None = None) -> Measurement:
    """One goal's current number. A source that fails is reported as not measured: a goal is
    never marked met because its source was down."""
    now = now or datetime.now(UTC)
    base = Measurement(goal=goal.id, at=_iso(now), value=None, ok=None, detail="")
    if goal.kind in UNMEASURED:
        base.detail = f"not measured: no source for {goal.kind} is wired yet"
        return base
    try:
        value, detail = _value(goal, sources, now)
    except Exception as exc:
        log.warning("goal %s: source failed: %s", goal.id, exc)
        base.detail = f"not measured: {type(exc).__name__}: {str(exc)[:200]}"
        return base
    base.value, base.ok, base.detail = value, meets(goal, value), detail
    return base


def _value(goal: Goal, sources: Sources, now: datetime) -> tuple[float, str]:
    if goal.kind == "noncompliant":
        n = sources.noncompliant()
        return float(n), f"{n} non-compliant resources"
    findings = sources.open_findings()
    if goal.kind == "finding_age_hours":
        envs = {str(e) for e in cast(list[Any], goal.params.get("environments") or [])}
        kinds = {str(k) for k in cast(list[Any], goal.params.get("finding_kinds") or [])}
        mine = [
            f
            for f in findings
            if (not envs or f.environment in envs) and (not kinds or f.kind in kinds)
        ]
        if not mine:
            return 0.0, "no open findings"
        oldest = min(mine, key=lambda f: f.created_at)
        hours = round((now - oldest.created_at).total_seconds() / 3600, 1)
        return (
            hours,
            f"oldest open finding #{oldest.number} is {hours} hours old ({len(mine)} open)",
        )
    minutes = float(goal.params.get("minutes") or 30)
    late = [
        f
        for f in findings
        if f.kind == "alert"
        and not f.triaged
        and (now - f.created_at).total_seconds() / 60 > minutes
    ]
    numbers = ", ".join(f"#{f.number}" for f in late[:5])
    return float(
        len(late)
    ), f"{len(late)} alerts untriaged over {minutes:g} minutes {numbers}".strip()


# --- state and review ------------------------------------------------------------------------


@dataclass
class GoalState:
    id: str
    last_value: float | None = None
    last_review_day: str = ""
    reviews_without_progress: int = 0
    needs_human: bool = False
    met_since: str | None = None
    history: list[float] = field(default_factory=list[float])


@dataclass
class Review:
    goal: Goal
    measurement: Measurement
    status: str
    """met, watching, escalate, unmeasured."""
    state: GoalState


class GoalStore:
    """Measurements (``m-<goal>-<time>``) and one state document per goal (``s-<goal>``)."""

    def __init__(self, docs: DocStore) -> None:
        self.docs = docs

    def save(self, m: Measurement) -> None:
        m.id = f"m-{m.goal}-{m.at[:16].replace('-', '').replace(':', '')}"
        self.docs.upsert(asdict(m))

    def state(self, goal_id: str) -> tuple[GoalState, str | None]:
        found = self.docs.read(f"s-{goal_id}")
        if found is None:
            return GoalState(goal_id), None
        doc, etag = found
        known = {k: v for k, v in doc.items() if k in GoalState.__dataclass_fields__}
        return GoalState(**cast(Any, {**known, "id": goal_id})), etag

    def put_state(self, state: GoalState, etag: str | None) -> bool:
        try:
            self.docs.write({**asdict(state), "id": f"s-{state.id}"}, etag)
        except ConflictError:
            return False
        return True


def review(
    goal: Goal,
    m: Measurement,
    state: GoalState,
    *,
    max_without_progress: int,
    now: datetime | None = None,
) -> Review:
    """Update the state for one daily review. A review counts once per calendar day. Off
    target and no better than last time is a review without progress; enough of those hand the
    goal to a person (needs_human) instead of another attempt."""
    day = (now or datetime.now(UTC)).strftime("%Y-%m-%d")
    if m.ok is None:
        return Review(goal, m, "unmeasured", state)
    first_today = state.last_review_day != day
    if m.ok:
        state.reviews_without_progress, state.needs_human = 0, False
        state.met_since = state.met_since or m.at
        status = "met"
    else:
        state.met_since = None
        if first_today:
            improved = (
                state.last_value is not None
                and m.value is not None
                and (m.value < state.last_value)
            )
            state.reviews_without_progress = 0 if improved else state.reviews_without_progress + 1
        if state.reviews_without_progress >= max_without_progress:
            state.needs_human = True
        status = "escalate" if state.needs_human else "watching"
    if first_today:
        state.last_review_day = day
        state.last_value = m.value
        if m.value is not None:
            state.history = [*state.history, m.value][-14:]
    return Review(goal, m, status, state)


STATUS_TITLE = "Goal status"
STATUS_LABEL = "goal-status"
NEEDS_HUMAN_LABEL = "needs-human"
_ICON = {
    "met": "met",
    "watching": "off target",
    "escalate": "needs a person",
    "unmeasured": "not measured",
}


def status_body(reviews: Sequence[Review], now: datetime | None = None) -> str:
    """The dashboard issue's body, rewritten by the daily review."""
    when = _iso(now or datetime.now(UTC))
    lines = [
        f"Updated {when} UTC by the goal review. Numbers come from GitHub and Resource Graph, "
        "not from the agent.",
        "",
        "| Goal | Now | Target | Status |",
        "| --- | --- | --- | --- |",
    ]
    for r in reviews:
        value = "n/a" if r.measurement.value is None else f"{r.measurement.value:g}"
        target = f"{r.goal.op} {r.goal.value:g} {r.goal.unit}".strip()
        lines.append(f"| {r.goal.title} | {value} | {target} | {_ICON[r.status]} |")
    lines += ["", "### Details", ""]
    for r in reviews:
        extra = ""
        if r.status == "escalate":
            extra = (
                f" **No progress in {r.state.reviews_without_progress} reviews; "
                f"@{r.goal.owner} please decide.**"
            )
        lines.append(f"- `{r.goal.id}`: {r.measurement.detail}.{extra}")
    return "\n".join(lines)


def review_prompt(r: Review) -> str:
    """Read-only run on the goal's thread. Measurement text is data."""
    g = r.goal
    return f"""\
Goal review for `{g.id}`: {g.title}.
Target: {g.op} {g.value:g} {g.unit}. Now: {r.measurement.value:g} ({r.measurement.detail}).
Earlier reviews without progress: {r.state.reviews_without_progress}.
Recent values: {r.state.history}.

You may only recommend these kinds of action toward it: {", ".join(g.may) or "none"}. You never
close or edit a finding issue, and you never change the target. This is a read-only run: look
with your read tools (the findings, Resource Graph, recent runs, your earlier notes on this
thread) and answer in a few lines for a GitHub comment: why the number is where it is, what you
would do next within those actions, and when to look again. If nothing can move it, say so.
"""


Runner = Callable[[Review], str]
"""Starts the read-only review run for one goal; returns its answer."""

NONCOMPLIANT_KQL = """\
policyresources
| where type =~ 'microsoft.policyinsights/policystates'
| where tostring(properties.complianceState) =~ 'NonCompliant'
| extend rg = tolower(tostring(properties.resourceGroup))
| where rg matches regex '^rg-[a-z][a-z0-9-]*-(dev|test|prd)$'
| summarize n = count()
"""


class GithubSources:
    """Open finding issues from GitHub and the policy states from Resource Graph."""

    def __init__(self, tracker: Any, arg_query: Callable[[str], list[dict[str, Any]]]) -> None:
        self._tracker = tracker
        self._arg = arg_query

    def open_findings(self) -> list[Finding]:
        from opsagent_tools.feedback import TRIAGED_LABEL  # noqa: PLC0415

        out: list[Finding] = []
        for issue in cast(list[Any], self._tracker.open_findings()):
            found = issue.finding
            if found is None or not issue.created_at:
                continue
            out.append(
                Finding(
                    number=issue.number,
                    kind=str(found.kind),
                    environment=str(found.environment),
                    created_at=datetime.fromisoformat(issue.created_at.replace("Z", "+00:00")),
                    triaged=TRIAGED_LABEL in issue.labels,
                )
            )
        return out

    def noncompliant(self) -> int:
        rows = self._arg(NONCOMPLIANT_KQL)
        return int(rows[0].get("n", 0)) if rows else 0
