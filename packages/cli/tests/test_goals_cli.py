"""`opsagent goals` and the goal-review job (M10 slice 4). Offline: fake sources and GitHub."""

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from typer.testing import CliRunner

from opsagent_agent.goals import Finding
from opsagent_agent.state import GOALS, FileDocs
from opsagent_cli import goals, main

runner = CliRunner()
REPO = Path(__file__).resolve().parents[3]


class FakeSources:
    def __init__(self, hours: float = 40.0) -> None:
        self.hours = hours

    def open_findings(self) -> list[Finding]:
        made = datetime.now(UTC) - timedelta(hours=self.hours)
        return [Finding(7, "drift", "dev", made)]

    def noncompliant(self) -> int:
        return 0


class FakeTracker:
    calls: ClassVar[list[tuple[str, Any]]] = []

    def __init__(self, _root: Path) -> None:
        pass

    def status_issue(self, title: str, label: str, body: str) -> Any:
        FakeTracker.calls.append(("status", body))
        return type("I", (), {"number": 5})()

    def add_labels(self, number: int, labels: list[str]) -> None:
        FakeTracker.calls.append(("labels", (number, labels)))

    def comment(self, number: int, text: str) -> None:
        FakeTracker.calls.append(("comment", text))


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A repo copy with the real goals.yaml and config, file state, fake GitHub."""
    shutil.copytree(
        REPO / "agent-config", tmp_path / "agent-config", ignore=shutil.ignore_patterns("evals")
    )
    shutil.copytree(REPO / "policies" / "data", tmp_path / "policies" / "data")
    FakeTracker.calls = []
    docs: dict[str, Any] = {GOALS: FileDocs(tmp_path / "state" / "goals")}

    def state_docs(_root: Path) -> tuple[None, dict[str, Any]]:
        return None, docs

    def sources(_root: Path) -> FakeSources:
        return FakeSources()

    monkeypatch.setattr(goals, "state_docs", state_docs)
    monkeypatch.setattr("opsagent_tools.feedback.IssueTracker", FakeTracker)
    monkeypatch.setattr(goals, "_sources", sources)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_goals_list_shows_every_goal(work: Path) -> None:
    out = runner.invoke(main.app, ["goals", "list"]).output
    assert "drift-age" in out
    assert "avm-freshness" in out


def test_measure_reports_met_missed_and_not_measured(work: Path) -> None:
    out = runner.invoke(main.app, ["goals", "measure"]).output
    assert "drift-age: MISSED" in out  # 40 hours old, target 24
    assert "policy-compliance: met" in out
    assert "budgets: not measured" in out


def test_review_updates_the_status_issue_without_a_model_run(work: Path) -> None:
    result = runner.invoke(main.app, ["goals", "review", "--no-model"])
    assert result.exit_code == 0, result.output
    status = next(v for k, v in FakeTracker.calls if k == "status")
    assert "| No drift finding stays open longer than 24 hours in dev and test | 40 |" in status
    assert not any(k == "labels" for k, _ in FakeTracker.calls)  # one review is not yet "stuck"


def test_a_goal_that_does_not_move_is_handed_to_a_person_once(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    from opsagent_agent.goals import GoalStore, load_goals  # noqa: PLC0415

    # Three earlier days of reviews at the same number: today's is the third without progress.
    store = GoalStore(FileDocs(work / "state" / "goals"))
    goal = next(g for g in load_goals(work) if g.id == "drift-age")
    state, etag = store.state(goal.id)
    state.reviews_without_progress, state.last_value = 2, 40.0
    state.last_review_day = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%d")
    store.put_state(state, etag)

    assert runner.invoke(main.app, ["goals", "review", "--no-model"]).exit_code == 0
    labels = [v for k, v in FakeTracker.calls if k == "labels"]
    assert labels == [(5, ["needs-human"])]
    comments = [v for k, v in FakeTracker.calls if k == "comment"]
    assert len(comments) == 1
    assert "needs a person" in comments[0]

    FakeTracker.calls.clear()  # the same day again: the label stays, no second comment
    runner.invoke(main.app, ["goals", "review", "--no-model"])
    assert not [v for k, v in FakeTracker.calls if k == "comment"]


def test_off_target_goals_get_a_read_only_review_up_to_the_limit(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    asked: list[str] = []

    def model(_root: Path, r: Any) -> str:
        asked.append(r.goal.id)
        return f"look at {r.goal.id}"

    monkeypatch.setattr(goals, "_model_review", model)
    assert goals.run_review(work, model=True) == 0
    assert asked == ["drift-age"]  # the only goal that is off target
    comment = next(v for k, v in FakeTracker.calls if k == "comment")
    assert "Review of `drift-age`" in comment


def test_a_failing_model_review_is_counted_not_fatal(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    def boom(_root: Path, _r: Any) -> str:
        raise RuntimeError("model down")

    monkeypatch.setattr(goals, "_model_review", boom)
    assert goals.run_review(work, model=True) == 1
    assert any(k == "status" for k, _ in FakeTracker.calls)
