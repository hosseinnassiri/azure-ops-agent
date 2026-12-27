from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from opsagent_agent.goals import (
    Finding,
    Goal,
    GoalError,
    GoalState,
    GoalStore,
    load_goals,
    measure,
    review,
    review_prompt,
    status_body,
)
from opsagent_agent.state import FileDocs

REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)


class FakeSources:
    def __init__(self, findings: list[Finding] | None = None, noncompliant: int = 0) -> None:
        self.findings = findings or []
        self.count = noncompliant
        self.broken = False

    def open_findings(self) -> list[Finding]:
        if self.broken:
            raise ConnectionError("github is down")
        return self.findings

    def noncompliant(self) -> int:
        return self.count


def _finding(n: int, hours: float, kind: str = "drift", env: str = "dev", triaged: bool = False):
    return Finding(n, kind, env, NOW - timedelta(hours=hours), triaged)


def _goal(kind: str, op: str, value: float, **params: object) -> Goal:
    return Goal("g", "title", "aramis", kind, params, op, value, "", ())


def test_the_repo_goals_load_and_are_valid() -> None:
    goals = {g.id: g for g in load_goals(REPO)}
    assert set(goals) == {
        "drift-age",
        "policy-compliance",
        "alert-triage",
        "budgets",
        "avm-freshness",
    }
    assert goals["drift-age"].value == 24
    assert "fix-run" in goals["drift-age"].may


def test_drift_age_uses_the_oldest_open_drift_finding_in_dev_and_test() -> None:
    goal = _goal(
        "finding_age_hours", "<=", 24, environments=["dev", "test"], finding_kinds=["drift"]
    )
    src = FakeSources(
        [
            _finding(1, 30, env="prd"),  # prd is not in the goal
            _finding(2, 50, kind="compliance"),  # another kind
            _finding(3, 20),
            _finding(4, 5, env="test"),
        ]
    )
    m = measure(goal, src, NOW)
    assert (m.value, m.ok) == (20.0, True)
    assert "#3" in m.detail
    src.findings.append(_finding(5, 26))
    assert measure(goal, src, NOW).ok is False


def test_no_findings_meets_the_age_goal() -> None:
    m = measure(_goal("finding_age_hours", "<=", 24), FakeSources(), NOW)
    assert (m.value, m.ok) == (0.0, True)


def test_alert_triage_counts_untriaged_alerts_older_than_the_window() -> None:
    goal = _goal("untriaged_alerts", "==", 0, minutes=30)
    src = FakeSources(
        [
            _finding(1, 0.1, kind="alert"),  # 6 minutes: still inside
            _finding(2, 1, kind="alert"),  # late
            _finding(3, 1, kind="alert", triaged=True),  # late but triaged
            _finding(4, 1, kind="drift"),  # not an alert
        ]
    )
    m = measure(goal, src, NOW)
    assert (m.value, m.ok) == (1.0, False)
    assert "#2" in m.detail


def test_noncompliant_goal() -> None:
    goal = _goal("noncompliant", "==", 0)
    assert measure(goal, FakeSources(noncompliant=0), NOW).ok is True
    assert measure(goal, FakeSources(noncompliant=2), NOW).ok is False


def test_a_failing_source_is_not_measured_never_met() -> None:
    src = FakeSources()
    src.broken = True
    m = measure(_goal("finding_age_hours", "<=", 24), src, NOW)
    assert m.ok is None
    assert m.value is None
    assert "github is down" in m.detail


@pytest.mark.parametrize("kind", ["cost", "avm_freshness"])
def test_metrics_without_a_source_are_reported_as_not_measured(kind: str) -> None:
    m = measure(_goal(kind, "<=", 50), FakeSources(), NOW)
    assert m.ok is None
    assert "no source" in m.detail


def _review(
    state: GoalState, value: float | None, ok: bool | None, day: int, goal: Goal | None = None
):
    goal = goal or _goal("noncompliant", "==", 0)
    from opsagent_agent.goals import Measurement  # noqa: PLC0415

    when = NOW + timedelta(days=day)
    m = Measurement("g", when.isoformat(), value, ok, "detail")
    return review(goal, m, state, max_without_progress=3, now=when)


def test_three_reviews_without_progress_hand_the_goal_to_a_person(tmp_path: Path) -> None:
    from opsagent_agent.goals import GoalState  # noqa: PLC0415

    state = GoalState("g")
    assert _review(state, 4, False, 0).status == "watching"  # first look: no earlier number
    assert state.reviews_without_progress == 1
    assert _review(state, 4, False, 1).status == "watching"  # not better
    assert _review(state, 5, False, 2).status == "escalate"  # worse
    assert state.needs_human


def test_progress_resets_the_count_and_a_met_goal_clears_it() -> None:
    from opsagent_agent.goals import GoalState  # noqa: PLC0415

    state = GoalState("g")
    _review(state, 4, False, 0)
    _review(state, 4, False, 1)
    assert state.reviews_without_progress == 2
    _review(state, 3, False, 2)  # better: progress
    assert state.reviews_without_progress == 0
    _review(state, 3, False, 3)
    r = _review(state, 0, True, 4)
    assert r.status == "met"
    assert not state.needs_human
    assert state.met_since


def test_a_review_counts_once_a_day() -> None:
    from opsagent_agent.goals import GoalState  # noqa: PLC0415

    state = GoalState("g")
    for _ in range(5):
        _review(state, 4, False, 0)  # the job ran five times the same day
    assert state.reviews_without_progress == 1


def test_not_measured_changes_nothing() -> None:
    from opsagent_agent.goals import GoalState  # noqa: PLC0415

    state = GoalState("g", reviews_without_progress=2)
    assert _review(state, None, None, 0).status == "unmeasured"
    assert state.reviews_without_progress == 2
    assert state.last_review_day == ""


def test_store_keeps_measurements_and_state(tmp_path: Path) -> None:
    from opsagent_agent.goals import Measurement  # noqa: PLC0415

    store = GoalStore(FileDocs(tmp_path))
    store.save(Measurement("g", "2026-12-27T09:00:00+00:00", 3.0, False, "d"))
    state, etag = store.state("g")
    assert etag is None
    assert state.id == "g"
    state.reviews_without_progress = 2
    assert store.put_state(state, etag)
    again, etag2 = store.state("g")
    assert again.reviews_without_progress == 2
    assert etag2
    assert not store.put_state(again, "stale-etag")  # someone else wrote first


def test_status_body_lists_every_goal_and_names_the_owner_when_stuck() -> None:
    from opsagent_agent.goals import GoalState  # noqa: PLC0415

    state = GoalState("g", reviews_without_progress=3, needs_human=True)
    goal = _goal("noncompliant", "==", 0)
    from opsagent_agent.goals import Measurement, Review  # noqa: PLC0415

    r = Review(
        goal, Measurement("g", NOW.isoformat(), 4.0, False, "4 non-compliant"), "escalate", state
    )
    body = status_body([r], NOW)
    assert "| title | 4 | == 0 | needs a person |" in body
    assert "@aramis please decide" in body
    assert "not from the agent" in body


def test_review_prompt_limits_the_actions_and_forbids_closing_issues() -> None:
    from opsagent_agent.goals import GoalState, Measurement, Review  # noqa: PLC0415

    goal = Goal("g", "t", "aramis", "noncompliant", {}, "==", 0, "resources", ("fix-run",))
    r = Review(
        goal, Measurement("g", NOW.isoformat(), 2.0, False, "2 bad"), "watching", GoalState("g")
    )
    text = review_prompt(r)
    assert "fix-run" in text
    assert "never\nclose or edit a finding issue" in text
    assert "read-only" in text


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("goals: []", "no goals"),
        (
            "goals:\n- {id: A, owner: x, metric: {kind: cost}, target: {op: '<=', value: 1}}",
            "lower-case",
        ),
        (
            "goals:\n- {id: a, owner: x, metric: {kind: nope}, target: {op: '<=', value: 1}}",
            "metric kind",
        ),
        (
            "goals:\n- {id: a, owner: x, metric: {kind: cost}, target: {op: '>', value: 1}}",
            "target needs",
        ),
        ("goals:\n- {id: a, metric: {kind: cost}, target: {op: '<=', value: 1}}", "owner"),
        (
            "goals:\n- {id: a, owner: x, metric: {kind: cost}, target: {op: '<=', value: 1}, may: [close-issue]}",
            "may must",
        ),
    ],
)
def test_invalid_goals_are_refused(tmp_path: Path, text: str, match: str) -> None:
    (tmp_path / "agent-config").mkdir()
    (tmp_path / "agent-config" / "goals.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(GoalError, match=match):
        load_goals(tmp_path)
