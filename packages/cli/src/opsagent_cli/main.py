"""``opsagent`` CLI. Talks to the Agent API only, never to Azure directly.

M0 ships ``health`` and ``version``; ``ask``, ``change``, ``runs`` and ``jobs`` follow the API.
``graph`` (M1) runs locally against Neo4j and Azure while the agent is local-first.
"""

from typing import Annotated

import httpx
import typer

from opsagent_cli import graph

app = typer.Typer(help="Ops Agent command line.", no_args_is_help=True)
app.add_typer(graph.app, name="graph")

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
