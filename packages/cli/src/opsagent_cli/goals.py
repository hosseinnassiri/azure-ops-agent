"""``opsagent goals``: measure the goals in agent-config/goals.yaml and review them (M10 slice 4).

Numbers come from GitHub and Resource Graph through code (opsagent_agent.goals), never from
what the agent wrote. ``review`` is the daily goal-review job: measure, update each goal's
state, rewrite the "Goal status" issue, and give a goal that is off target one read-only
model run on its own thread (``goal:<id>``), at most ``max_model_reviews`` a day.
"""

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from opsagent_cli.agent import fail, load_settings, new_run_id, state_docs

app = typer.Typer(help="Goals the agent works toward: measure and review.")

NoModelOpt = Annotated[
    bool, typer.Option("--no-model", help="Measure and update the status only; no model run.")
]


def _sources(root: Path) -> Any:
    from opsagent_agent.goals import GithubSources  # noqa: PLC0415
    from opsagent_graph.sync.azure import ResourceGraph, credential  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker  # noqa: PLC0415

    settings = load_settings(root)

    def query(kql: str) -> list[dict[str, Any]]:
        if not settings.subscription_id:
            raise RuntimeError("AZURE_SUBSCRIPTION_ID is not set")
        return ResourceGraph(credential(), settings.subscription_id).query(kql)

    return GithubSources(IssueTracker(root), query)


def _model_review(root: Path, r: Any) -> str:
    """Read-only run on the goal's own thread; it sees its earlier reviews."""
    from opsagent_agent.goals import review_prompt  # noqa: PLC0415
    from opsagent_agent.runtime import open_runtime  # noqa: PLC0415
    from opsagent_cli.agent import run_turn  # noqa: PLC0415

    settings = load_settings(root)
    run_id = new_run_id()
    with open_runtime(settings, root) as rt:
        answer = run_turn(
            rt,
            review_prompt(r),
            f"goal:{r.goal.id}",
            settings,
            True,
            run_id=run_id,
            trigger="goal",
            park=True,
        )
    return f"{answer.strip()}\n\n_Run `{run_id}`._"


def run_review(root: Path, *, model: bool = True) -> int:
    """The goal-review job. Returns the number of failures."""
    from opsagent_agent.goals import (  # noqa: PLC0415
        NEEDS_HUMAN_LABEL,
        STATUS_LABEL,
        STATUS_TITLE,
        GoalStore,
        load_goals,
        measure,
        review,
        status_body,
    )
    from opsagent_agent.state import GOALS  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker  # noqa: PLC0415

    settings, docs = state_docs(root)
    store = GoalStore(docs[GOALS])
    sources = _sources(root)
    now = datetime.now(UTC)
    limit = _goal_limits(root)
    reviews: list[Any] = []
    newly: set[str] = set()
    for goal in load_goals(root):
        m = measure(goal, sources, now)
        store.save(m)
        state, etag = store.state(goal.id)
        was = state.needs_human
        r = review(goal, m, state, max_without_progress=limit[0], now=now)
        if not store.put_state(state, etag):
            typer.secho(f"note: {goal.id} state changed under us; skipped", fg="yellow", err=True)
        if state.needs_human and not was:
            newly.add(goal.id)
        reviews.append(r)
        typer.echo(f"{goal.id}: {r.status} ({m.detail})")
    tracker = IssueTracker(root)
    issue = tracker.status_issue(STATUS_TITLE, STATUS_LABEL, status_body(reviews, now))
    typer.echo(f"status issue: #{issue.number}")
    escalated = [r for r in reviews if r.status == "escalate"]
    if escalated:
        tracker.add_labels(issue.number, [NEEDS_HUMAN_LABEL])
    for r in escalated:
        if r.goal.id in newly:
            tracker.comment(
                issue.number,
                f"### Goal `{r.goal.id}` needs a person\n\nNo progress in "
                f"{r.state.reviews_without_progress} reviews: {r.measurement.detail}. "
                f"@{r.goal.owner}, please decide what to do; the agent stops retrying this one.",
            )
    failed = 0
    if model:
        for r in [r for r in reviews if r.status == "watching"][: limit[1]]:
            try:
                answer = _model_review(root, r)
                tracker.comment(issue.number, f"### Review of `{r.goal.id}`\n\n{answer}")
            except Exception as exc:  # one goal's failure must not stop the others
                failed += 1
                typer.secho(f"error: review of {r.goal.id} failed: {exc}", fg="red", err=True)
    del settings
    return failed


def _goal_limits(root: Path) -> tuple[int, int]:
    """(max_reviews_without_progress, max_model_reviews) from policies/data/config.yaml."""
    import yaml  # noqa: PLC0415

    raw = yaml.safe_load((root / "policies" / "data" / "config.yaml").read_text(encoding="utf-8"))
    data = cast(dict[str, Any], raw or {})
    config = cast(dict[str, Any], data.get("opsagent_config") or {})
    goals = cast(dict[str, Any], config.get("goals") or {})
    return (
        int(goals.get("max_reviews_without_progress", 3)),
        int(goals.get("max_model_reviews", 2)),
    )


@app.command("list")
def list_goals() -> None:
    """The goals in agent-config/goals.yaml and their targets."""
    from opsagent_agent.goals import GoalError, load_goals  # noqa: PLC0415

    try:
        goals = load_goals(Path(os.getcwd()))
    except GoalError as exc:
        fail(exc)
    for g in goals:
        typer.echo(f"{g.id}: {g.title}  [{g.kind} {g.op} {g.value:g} {g.unit}] owner {g.owner}")


@app.command("measure")
def measure_goals(
    store: Annotated[bool, typer.Option("--store/--no-store", help="Keep the measurement.")] = True,
) -> None:
    """Measure every goal now from the source systems. Changes nothing but the stored numbers."""
    from opsagent_agent.goals import GoalError, GoalStore, load_goals, measure  # noqa: PLC0415
    from opsagent_agent.state import GOALS  # noqa: PLC0415

    root = Path(os.getcwd())
    try:
        goals = load_goals(root)
        sources = _sources(root)
        goal_store = GoalStore(state_docs(root)[1][GOALS]) if store else None
    except GoalError as exc:
        fail(exc)
    for g in goals:
        m = measure(g, sources)
        if goal_store is not None:
            goal_store.save(m)
        verdict = {True: "met", False: "MISSED", None: "not measured"}[m.ok]
        typer.echo(f"{g.id}: {verdict}  {m.detail}")


@app.command("review")
def review_goals(no_model: NoModelOpt = False) -> None:
    """The goal review: measure, update state and the "Goal status" issue, review what is off."""
    try:
        failed = run_review(Path(os.getcwd()), model=not no_model)
    except Exception as exc:
        fail(exc)
    if failed:
        raise typer.Exit(code=1)
