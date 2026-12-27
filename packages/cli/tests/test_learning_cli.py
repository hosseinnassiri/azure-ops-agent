"""`opsagent learn run` (M10 slice 5). Offline: file state, fake model and fake GitHub."""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from opsagent_agent.learning import LessonStore
from opsagent_agent.state import LESSONS, RUNS, FileDocs
from opsagent_cli import learning

REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 28, 3, 15, tzinfo=UTC)  # a Monday


class FakeTracker:
    def __init__(self, pulls: dict[int, dict[str, Any]]) -> None:
        self.pulls, self.digests = pulls, []

    def api(self, path: str) -> dict[str, Any]:
        return self.pulls[int(path.rsplit("/", 1)[-1])]

    def status_issue(self, title: str, label: str, body: str) -> None:
        self.digests.append((title, label, body))


def run_doc(run_id: str, **kw: Any) -> dict[str, Any]:
    return {
        "id": run_id,
        "status": "done",
        "kind": "change",
        "trigger": "fix",
        "started_at": "2026-12-27T01:00:00+00:00",
        "ended_at": "2026-12-27T01:05:00+00:00",
        "answer": "Opened a pull request.",
        **kw,
    }


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    (tmp_path / "policies").mkdir()
    shutil.copytree(REPO / "policies" / "data", tmp_path / "policies" / "data")
    docs: dict[str, Any] = {
        RUNS: FileDocs(tmp_path / "state" / "runs"),
        LESSONS: FileDocs(tmp_path / "state" / "lessons"),
    }

    def state_docs(_root: Path) -> tuple[None, dict[str, Any]]:
        return None, docs

    monkeypatch.setattr(learning, "state_docs", state_docs)
    return tmp_path, docs


def test_rejected_pull_request_becomes_a_lesson_the_next_run_can_find(
    work: tuple[Path, dict[str, Any]],
) -> None:
    root, docs = work
    docs[RUNS].upsert(run_doc("r1", prs=["https://github.com/o/r/pull/7"]))
    docs[RUNS].upsert(run_doc("r2", kind="qa"))  # a question: no model call
    prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return (
            '[{"text": "Do not add a public endpoint to storage in pilot.", "tags": ["storage"]}]'
        )

    tracker = FakeTracker({7: {"state": "closed", "merged_at": None}})
    assert learning.run_learning(root, ask=ask, tracker=tracker, now=NOW) == 0
    assert len(prompts) == 1
    assert "closed-unmerged" in prompts[0]
    [lesson] = LessonStore(docs[LESSONS]).active()
    assert lesson.source_run == "r1"
    assert lesson.outcome == "closed-unmerged"
    stored = {d["id"]: d for d in docs[RUNS].recent(10, "started_at")}
    assert stored["r1"]["reflected_at"]
    assert stored["r2"]["reflected_at"]
    # Monday: the digest was rewritten
    assert tracker.digests[0][:2] == ("Agent learning", "agent-learning")
    # a second night does not reflect again
    assert learning.run_learning(root, ask=ask, tracker=tracker, now=NOW) == 0
    assert len(prompts) == 1


def test_open_pull_request_waits_and_the_model_cap_holds(
    work: tuple[Path, dict[str, Any]],
) -> None:
    root, docs = work
    docs[RUNS].upsert(run_doc("wait", prs=["https://github.com/o/r/pull/1"]))
    for i in range(8):
        docs[RUNS].upsert(run_doc(f"f{i}", status="failed", error="boom"))
    calls: list[str] = []

    def ask(prompt: str) -> str:
        calls.append(prompt)
        return "[]"

    tracker = FakeTracker({1: {"state": "open"}})
    assert learning.run_learning(root, ask=ask, tracker=tracker, now=NOW) == 0
    assert len(calls) == 5  # max_reflections in policies/data/config.yaml
    stored = {d["id"]: d for d in docs[RUNS].recent(20, "started_at")}
    assert stored["wait"]["outcome"] == "open"
    assert "reflected_at" not in stored["wait"]


def test_a_failing_model_or_github_is_reported_not_fatal(
    work: tuple[Path, dict[str, Any]],
) -> None:
    root, docs = work
    docs[RUNS].upsert(run_doc("r1", prs=["https://github.com/o/r/pull/7"]))
    docs[RUNS].upsert(run_doc("r2", status="failed", error="boom"))

    class Down(FakeTracker):
        def api(self, path: str) -> dict[str, Any]:
            raise RuntimeError("github down")

    def ask(_prompt: str) -> str:
        raise RuntimeError("model down")

    failed = learning.run_learning(root, ask=ask, tracker=Down({}), now=NOW)
    assert failed == 2  # outcomes and the reflection
    stored = {d["id"]: d for d in docs[RUNS].recent(5, "started_at")}
    assert "reflected_at" not in stored["r2"]  # tried again tomorrow
    assert "reflected_at" not in stored["r1"]  # still waiting for its pull request
