"""``opsagent`` CLI. Talks to the Agent API only, never to Azure directly.

``health`` and ``version`` call the API. While the agent is local-first, ``ask``, ``chat``
(M2), ``change`` (M3), ``scan``, ``fix`` and ``jobs`` (M5), ``design`` and ``build`` (M6) and
``graph`` (M1) run in this process against the local stack and Azure.
"""

from typing import Annotated

import httpx
import typer

from opsagent_cli import agent, build, e2e, evals, feedback, goals, graph, learning

app = typer.Typer(help="Ops Agent command line.", no_args_is_help=True)
app.add_typer(graph.app, name="graph")
app.command()(agent.ask)
app.command()(agent.chat)
app.command()(agent.change)
app.command()(agent.design)
app.command()(agent.pause)
app.command()(agent.resume)
app.add_typer(agent.runs_app, name="runs")
app.command()(build.build)
app.command()(feedback.scan)
app.command()(feedback.fix)
app.add_typer(feedback.jobs_app, name="jobs")
app.add_typer(goals.app, name="goals")
app.add_typer(learning.app, name="learn")
app.add_typer(e2e.app, name="e2e")
app.add_typer(evals.app, name="eval")

ApiUrl = Annotated[str, typer.Option(envvar="OPSAGENT_API_URL", help="Agent API base URL.")]


@app.command()
def health(api_url: ApiUrl = "http://localhost:8000") -> None:
    """Check that the Agent API is up."""
    try:
        resp = httpx.get(f"{api_url.rstrip('/')}/healthz", timeout=5)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        typer.echo(f"unhealthy: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo("ok")


@app.command()
def version(api_url: ApiUrl = "http://localhost:8000") -> None:
    """Show the API version and the configured region and pilot workload."""
    resp = httpx.get(f"{api_url.rstrip('/')}/version", timeout=5)
    resp.raise_for_status()
    for key, value in resp.json().items():
        typer.echo(f"{key}: {value if value is not None else '(not set)'}")


if __name__ == "__main__":
    app()
