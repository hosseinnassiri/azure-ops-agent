"""``opsagent graph``: schema migrations and sync jobs for the estate graph.

These run in-process against Neo4j and Azure, because during the POC the agent and its
stores run on your machine. They move behind the API's /jobs endpoints with the worker.
"""

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from opsagent_core import Settings

app = typer.Typer(help="Estate graph: migrations and sync.", no_args_is_help=True)


class Source(StrEnum):
    ALL = "all"
    RESOURCES = "resources"
    BICEP = "bicep"
    POLICY = "policy"
    HEALTH = "health"


@app.command()
def migrate() -> None:
    """Create constraints and indexes in Neo4j (safe to re-run)."""
    from opsagent_graph import migrate as run_migrations  # noqa: PLC0415
    from opsagent_graph import open_driver  # noqa: PLC0415

    with open_driver(Settings()) as driver:
        applied = run_migrations(driver)
    typer.echo(f"applied migrations: {applied}" if applied else "schema is up to date")


@app.command()
def sync(
    full: Annotated[bool, typer.Option(help="Also delete what Azure no longer reports.")] = False,
    only: Annotated[Source, typer.Option(help="Run one source only.")] = Source.ALL,
    repo: Annotated[Path, typer.Option(help="Repo root for the Bicep sync.")] = Path(),
    with_migrate: Annotated[
        bool,
        typer.Option(
            "--migrate",
            help="Apply schema migrations first (an empty graph, e.g. the agent's own "
            "Neo4j in Azure on its first run).",
        ),
    ] = False,
) -> None:
    """Load the subscription from Resource Graph, the repo's Bicep and stacks, policy
    compliance and the workloads' health models into Neo4j."""
    from opsagent_graph import GraphWriter, open_driver  # noqa: PLC0415
    from opsagent_graph.runner import (  # noqa: PLC0415
        SyncReport,
        resource_group_names,
        sync_bicep,
        sync_health_models,
        sync_policy,
        sync_resources,
    )
    from opsagent_graph.sync.azure import ResourceGraph, Stacks, credential  # noqa: PLC0415
    from opsagent_tools.health import arm_client  # noqa: PLC0415

    settings = Settings()
    if not settings.subscription_id:
        typer.echo("AZURE_SUBSCRIPTION_ID is not set (run scripts/local-env.sh)", err=True)
        raise typer.Exit(code=2)
    if with_migrate:
        migrate()
    cred = credential()
    arg = ResourceGraph(cred, settings.subscription_id)
    stacks = Stacks(cred, settings.subscription_id)

    def list_stacks(groups: list[str]) -> list[dict[str, object]]:
        out = stacks.list_all()
        for g in groups:
            out.extend(stacks.list_in(g))
        return out

    report = SyncReport()
    with open_driver(settings) as driver:
        writer = GraphWriter(driver)
        if only in (Source.ALL, Source.RESOURCES):
            sync_resources(writer, arg.query, full=full, report=report)
        if only in (Source.ALL, Source.BICEP):
            groups = resource_group_names(arg.query)
            sync_bicep(writer, repo.resolve(), groups, list_stacks, full=full, report=report)
        if only in (Source.ALL, Source.POLICY):
            sync_policy(writer, arg.query, report=report)
        if only in (Source.ALL, Source.HEALTH):
            arm_get, _ = arm_client(
                lambda: cred.get_token("https://management.azure.com/.default").token
            )
            sync_health_models(writer, arg.query, arm_get, report=report)
    for line in report.lines():
        typer.echo(line)
