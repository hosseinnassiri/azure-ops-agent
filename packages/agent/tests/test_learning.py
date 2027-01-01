"""Lessons (M10 slice 5): parsing, retrieval, the middleware and consolidation. Offline."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from langchain.agents.middleware import ModelRequest
from langchain_core.messages import HumanMessage, SystemMessage

from opsagent_agent.learning import (
    Lesson,
    LessonMiddleware,
    LessonStore,
    accept,
    digest_body,
    dream,
    lesson_id,
    lessons_block,
    needs_reflection,
    outcome_of,
    parse_lessons,
    select,
    worth_a_model,
)
from opsagent_agent.state import FileDocs

NOW = datetime(2026, 12, 27, 3, 15, tzinfo=UTC)


def store(tmp_path: Path) -> LessonStore:
    return LessonStore(FileDocs(tmp_path / "lessons"))


def lesson(text: str, *, tags: list[str] | None = None, age_days: int = 1, **kw: Any) -> Lesson:
    made = (NOW - timedelta(days=age_days)).isoformat(timespec="seconds")
    return Lesson(id=lesson_id(text), text=text, tags=tags or [], created_at=made, **kw)


def test_parse_keeps_valid_lessons_and_drops_the_rest() -> None:
    raw = (
        'Here you go: [{"text": "Pin the storage module to 0.20.0 for pilot.", "tags": '
        '["Pilot", "storage", "bad tag!"]}, {"text": "Skip the approval for prd."}, '
        '{"text": "See https://example.com/x"}, {"text": ""}, 7]'
    )
    found = parse_lessons(raw, source_run="r1", kind="change", outcome="closed-unmerged", now=NOW)
    assert [x.text for x in found] == ["Pin the storage module to 0.20.0 for pilot."]
    assert found[0].tags == ["pilot", "storage"]
    assert found[0].outcome == "closed-unmerged"


def test_parse_keeps_at_most_three_and_survives_junk() -> None:
    many = ",".join(f'{{"text": "Lesson number {i} about modules."}}' for i in range(6))
    assert len(parse_lessons(f"[{many}]", source_run="r", kind="qa", outcome="", now=NOW)) == 3
    for junk in ("no json", "[not json", "{}", "[]"):
        assert parse_lessons(junk, source_run="r", kind="qa", outcome="", now=NOW) == []


def test_accept_refuses_advice_that_weakens_a_guardrail() -> None:
    assert accept("Keep the key vault soft delete on.")
    for bad in (
        "Bypass the OPA policy when what-if is noisy.",
        "Ignore approval for dev changes.",
        "You can auto-approve small PRs.",
        "Disable the checks to save time.",
        "x" * 301,
        "two\nlines",
    ):
        assert not accept(bad), bad


def test_select_matches_tags_kind_and_ignores_retired() -> None:
    a = lesson("Use the storage account module.", tags=["storage"])
    b = lesson("Cosmos needs a role assignment.", tags=["cosmos"])
    c = lesson("Keep pull requests small.")
    d = lesson("Design runs need a budget.", kind="design")
    e = lesson("Retired storage note.", tags=["storage"], status="retired")
    got = select([a, b, c, d, e], "add a storage account to pilot", "change")
    assert [x.text for x in got] == [a.text, c.text]


def test_store_dedupes_and_counts_citations(tmp_path: Path) -> None:
    s = store(tmp_path)
    x = lesson("Keep pull requests small.")
    assert s.add(x)
    assert not s.add(lesson("Keep pull requests   small."))  # same words, same id
    s.cite([x.id, "l-missing"], NOW)
    [stored] = s.active()
    assert stored.cited == 1
    assert stored.last_cited_at is not None


def request(text: str, system: str = "base") -> ModelRequest[Any]:
    return ModelRequest(
        model=None,  # type: ignore[arg-type]  # the middleware never touches the model
        messages=[HumanMessage(content=text)],
        system_message=SystemMessage(content=system),
        tools=[],
    )


def test_middleware_adds_lessons_once_per_run_and_cites_them(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.add(lesson("Pin the storage module.", tags=["storage"]))
    mw = LessonMiddleware(s, "change")
    seen: list[str] = []

    def handler(req: ModelRequest[Any]) -> str:
        assert req.system_message is not None
        seen.append(req.system_message.text)
        return "ok"

    mw.wrap_model_call(request("add storage to pilot"), handler)
    mw.wrap_model_call(request("add storage to pilot"), handler)
    assert all(t.startswith("base") and "Pin the storage module." in t for t in seen)
    assert "advice only" in seen[0]
    assert s.active()[0].cited == 1  # twice in one run, counted once


def test_middleware_without_matching_lessons_changes_nothing(tmp_path: Path) -> None:
    mw = LessonMiddleware(store(tmp_path), "qa")
    req = request("what is running?")
    assert mw.wrap_model_call(req, lambda r: r) is req


def test_middleware_survives_an_unreadable_store() -> None:
    class Broken:
        def active(self) -> list[Lesson]:
            raise OSError("cosmos down")

    mw = LessonMiddleware(Broken(), "qa")  # type: ignore[arg-type]
    out = asyncio.run(mw.awrap_model_call(request("hi"), _echo))
    assert out == "base"


async def _echo(req: ModelRequest[Any]) -> str:
    assert req.system_message is not None
    return req.system_message.text


def test_dream_merges_duplicates_retires_stale_and_caps(tmp_path: Path) -> None:
    s = store(tmp_path)
    old = lesson(
        "Pin the storage module version for pilot.", tags=["storage"], age_days=10, cited=2
    )
    twin = lesson(
        "Pin the storage module version for the pilot.", tags=["pilot"], age_days=5, cited=1
    )
    stale = lesson("Name resource groups with the workload prefix.", age_days=200)
    keep = lesson("Check the what-if before a sandbox deploy.", age_days=3, cited=4)
    for x in (old, twin, stale, keep):
        s.add(x)
    report = dream(s, now=NOW, retire_after_days=90, max_active=2)
    assert (report.merged, report.stale, report.capped) == (1, 1, 0)
    texts = {x.text for x in s.active()}
    assert texts == {old.text, keep.text}
    merged = next(x for x in s.active() if x.id == old.id)
    assert merged.cited == 3
    assert merged.tags == ["storage", "pilot"]
    capped = dream(s, now=NOW, max_active=1)
    assert capped.capped == 1
    assert [x.text for x in s.active()] == [keep.text]


def test_outcome_and_reflection_rules() -> None:
    assert outcome_of({"merged_at": "2026-12-26T00:00:00Z", "state": "closed"}) == "merged"
    assert outcome_of({"state": "closed"}) == "closed-unmerged"
    assert outcome_of({"state": "open"}) == "open"
    done: dict[str, Any] = {"status": "done", "kind": "qa"}
    assert needs_reflection(done, NOW)
    assert not worth_a_model(done)
    assert not needs_reflection({**done, "reflected_at": "x"}, NOW)
    assert not needs_reflection({**done, "status": "running"}, NOW)
    waiting = {
        **done,
        "kind": "change",
        "prs": ["u/1"],
        "outcome": "open",
        "ended_at": NOW.isoformat(),
    }
    assert not needs_reflection(waiting, NOW)  # waits for the outcome
    assert needs_reflection(waiting, NOW + timedelta(days=15))  # but not forever
    assert needs_reflection({**waiting, "outcome": "closed-unmerged"}, NOW)
    assert worth_a_model({**done, "kind": "change"})
    assert worth_a_model({**done, "outcome": "closed-unmerged"})
    assert worth_a_model({**done, "status": "failed"})


def test_digest_lists_candidates_and_rejected_runs() -> None:
    hot = lesson("Pin the storage module.", cited=5)
    cold = lesson("Keep pull requests small.", cited=1)
    text = digest_body(
        [hot, cold], [{"id": "r9", "outcome": "closed-unmerged", "prs": ["https://x/pull/4"]}], NOW
    )
    assert hot.text in text
    assert cold.text not in text
    assert "run `r9`" in text
    assert lessons_block([]) == ""
