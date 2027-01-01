"""``opsagent learn``: the learning job and a look at the lessons (M10 slice 5).

``run`` is the nightly ``learning`` job: attach the outcome of each run's pull requests,
reflect on finished runs that changed something, failed or were rejected (one cheap model call
each, at most ``max_reflections`` a night), consolidate the lessons, and on Mondays rewrite the
"Agent learning" issue. It never edits prompts, skills or code.
"""

import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from opsagent_cli.agent import fail, load_settings, state_docs

app = typer.Typer(help="Lessons the agent keeps from its runs.")
log = logging.getLogger(__name__)

Ask = Callable[[str], str]


def _limits(root: Path) -> dict[str, int]:
    import yaml  # noqa: PLC0415

    raw = yaml.safe_load((root / "policies" / "data" / "config.yaml").read_text(encoding="utf-8"))
    data = cast(dict[str, Any], raw or {})
    config = cast(dict[str, Any], data.get("opsagent_config") or {})
    found = cast(dict[str, Any], config.get("learning") or {})
    defaults = {
        "max_reflections": 5,
        "retire_after_days": 90,
        "max_active_lessons": 50,
        "digest_weekday": 0,
    }
    return {k: int(found.get(k, v)) for k, v in defaults.items()}


def _cheap_model(root: Path) -> Ask:
    from opsagent_agent.models import foundry_model_factory  # noqa: PLC0415
    from opsagent_core.settings import ModelRole  # noqa: PLC0415

    model = foundry_model_factory(load_settings(root))(ModelRole.CHEAP)

    def ask(prompt: str) -> str:
        return str(model.invoke(prompt).text)

    return ask


def _pull_request_number(url: str) -> int | None:
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None


def attach_outcomes(runs_docs: Any, tracker: Any, runs: list[dict[str, Any]]) -> int:
    """Set ``outcome`` on runs with pull requests that have not ended up merged or closed.
    A run with several pull requests takes the worst news: closed-unmerged, then open."""
    from opsagent_agent.learning import outcome_of  # noqa: PLC0415

    changed = 0
    for run in runs:
        prs = cast(list[str], run.get("prs") or [])
        if not prs or run.get("outcome") in ("merged", "closed-unmerged"):
            continue
        seen: list[str] = []
        for url in prs:
            number = _pull_request_number(url)
            if number is None:
                continue
            seen.append(outcome_of(tracker.api(f"repos/{{owner}}/{{repo}}/pulls/{number}")))
        if not seen:
            continue
        outcome = (
            "closed-unmerged"
            if "closed-unmerged" in seen
            else "open"
            if "open" in seen
            else "merged"
        )
        if outcome != run.get("outcome"):
            run["outcome"] = outcome
            runs_docs.upsert(run)
            changed += 1
    return changed


def run_learning(
    root: Path,
    *,
    ask: Ask | None = None,
    tracker: Any | None = None,
    now: datetime | None = None,
) -> int:
    """The nightly learning job. Returns the number of failures."""
    from opsagent_agent.learning import (  # noqa: PLC0415
        DIGEST_LABEL,
        DIGEST_TITLE,
        LessonStore,
        digest_body,
        dream,
        needs_reflection,
        parse_lessons,
        reflection_prompt,
        worth_a_model,
    )
    from opsagent_agent.state import LESSONS, RUNS  # noqa: PLC0415

    _, docs = state_docs(root)
    limits = _limits(root)
    now = now or datetime.now(UTC)
    if tracker is None:
        from opsagent_tools.feedback import IssueTracker  # noqa: PLC0415

        tracker = IssueTracker(root)
    store = LessonStore(docs[LESSONS])
    runs = cast(list[dict[str, Any]], docs[RUNS].recent(300, "started_at"))
    failed = 0
    try:
        n = attach_outcomes(docs[RUNS], tracker, runs)
        typer.echo(f"outcomes: {n} run(s) updated")
    except Exception as exc:  # GitHub being down must not stop reflection on the rest
        failed += 1
        typer.secho(f"outcomes failed: {exc}", fg=typer.colors.RED, err=True)
    reflected = added = 0
    for run in runs:
        if not needs_reflection(run, now):
            continue
        if worth_a_model(run):
            if reflected >= limits["max_reflections"]:
                continue
            ask = ask or _cheap_model(root)
            reflected += 1
            try:
                found = parse_lessons(
                    ask(reflection_prompt(run)),
                    source_run=str(run["id"]),
                    kind=str(run.get("kind") or ""),
                    outcome=str(run.get("outcome") or ""),
                    now=now,
                )
            except Exception as exc:  # one run's failure leaves it for tomorrow
                failed += 1
                typer.secho(
                    f"reflection on {run['id']} failed: {exc}", fg=typer.colors.RED, err=True
                )
                continue
            added += sum(1 for lesson in found if store.add(lesson))
        run["reflected_at"] = now.isoformat(timespec="seconds")
        docs[RUNS].upsert(run)
    typer.echo(f"reflection: {reflected} model call(s), {added} new lesson(s)")
    report = dream(
        store,
        now=now,
        retire_after_days=limits["retire_after_days"],
        max_active=limits["max_active_lessons"],
    )
    typer.echo(f"dreaming: {report.line()}")
    if now.weekday() == limits["digest_weekday"]:
        try:
            tracker.status_issue(
                DIGEST_TITLE, DIGEST_LABEL, digest_body(store.everything(), runs, now)
            )
        except Exception as exc:
            failed += 1
            typer.secho(f"digest failed: {exc}", fg=typer.colors.RED, err=True)
    return failed


@app.command("run")
def run() -> None:
    """The learning job: outcomes, reflection, consolidation, weekly digest."""
    raise typer.Exit(code=1 if run_learning(Path(os.getcwd())) else 0)


@app.command("list")
def list_lessons(
    all_: Annotated[bool, typer.Option("--all", help="Include retired lessons.")] = False,
) -> None:
    """The lessons the agent keeps."""
    from opsagent_agent.learning import LessonStore  # noqa: PLC0415
    from opsagent_agent.state import LESSONS  # noqa: PLC0415

    _, docs = state_docs(Path(os.getcwd()))
    store = LessonStore(docs[LESSONS])
    try:
        lessons = store.everything() if all_ else store.active()
    except Exception as exc:
        fail(exc)
    for x in sorted(lessons, key=lambda x: -x.cited):
        mark = "" if x.status == "active" else f" [retired: {x.retired_reason}]"
        typer.echo(f"{x.id}  cited {x.cited}x  [{', '.join(x.tags)}]  {x.text}{mark}")
    if not lessons:
        typer.echo("no lessons yet")
