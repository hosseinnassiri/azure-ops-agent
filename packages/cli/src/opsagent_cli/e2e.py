"""``opsagent e2e``: live feedback loop scenarios (opsagent_agent.e2e).

Each scenario breaks a workload environment on purpose (dev or test), drives the agent's
own jobs (scan, fix, alert triage) one command at a time, checks on GitHub what the agent
did, and then puts everything back: closes the run's pull requests and issues and redeploys
main. Azure CLI commands run as you (``az login``), the agent's steps as the agent.

Stop ``opsagent jobs serve`` first: it reacts to the same faults on its own and races the run.
"""

import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer

from opsagent_cli.agent import fail, load_settings, new_run_id

OUT = Path(".opsagent") / "e2e"
ACTIVE = OUT / "active"

app = typer.Typer(help="Live feedback loop scenarios against a real workload environment.")


def _scenarios(root: Path) -> list[Any]:
    from opsagent_agent.e2e import LIVE_DIR, LiveScenarioError, load_live_scenarios  # noqa: PLC0415

    try:
        return load_live_scenarios(root / LIVE_DIR)
    except LiveScenarioError as exc:
        fail(exc)


@app.command("list")
def list_scenarios() -> None:
    """List the live scenarios (agent-config/evals/live)."""
    for s in _scenarios(Path(os.getcwd())):
        paused = f"  (paused: {s.paused})" if s.paused else ""
        typer.echo(f"{s.name}  [{s.target}]{paused}\n    {s.description}")


def _az(args: Any) -> str:
    exe = shutil.which("az")
    if exe is None:
        raise RuntimeError("Azure CLI (az) is not installed or not on PATH")
    from opsagent_tools.proc import run_cli  # noqa: PLC0415

    proc = run_cli([exe, *args, "--only-show-errors"], timeout=900)
    if proc.returncode != 0:
        raise RuntimeError(f"az {' '.join(args[:3])} failed: {(proc.stderr or proc.stdout)[-800:]}")
    return proc.stdout


def _backends(root: Path, run_dir: Path) -> Any:
    import httpx  # noqa: PLC0415

    from opsagent_agent.e2e import Backends  # noqa: PLC0415
    from opsagent_agent.feedback import FIRED_ALERTS_KQL  # noqa: PLC0415
    from opsagent_graph.sync.azure import ResourceGraph, credential  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker  # noqa: PLC0415
    from opsagent_tools.health import arm_client, read_health_state  # noqa: PLC0415

    settings = load_settings(root)
    if not settings.subscription_id:
        raise RuntimeError("AZURE_SUBSCRIPTION_ID is not set (run scripts/local-env.sh)")
    cred = credential()
    graph = ResourceGraph(cred, settings.subscription_id)
    arm_get, arm_post = arm_client(
        lambda: cred.get_token("https://management.azure.com/.default").token
    )
    subscription = settings.subscription_id
    tracker = IssueTracker(root)

    def opsagent(args: Any, log_name: str) -> int:
        run_dir.mkdir(parents=True, exist_ok=True)
        log = run_dir / f"{log_name}.log"
        typer.secho(f"  opsagent {' '.join(args)}  (log: {log})", fg=typer.colors.BRIGHT_BLACK)
        with log.open("ab") as out:
            return subprocess.run(  # noqa: S603 - this interpreter, fixed opsagent commands
                [sys.executable, "-m", "opsagent_cli.main", *args],
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                check=False,
                cwd=root,
            ).returncode

    def http_get(url: str) -> tuple[int, str]:
        try:
            resp = httpx.get(url, timeout=30, follow_redirects=True)
            return resp.status_code, resp.text[:500]
        except httpx.HTTPError as exc:
            return 0, str(exc)

    def log(msg: str) -> None:
        typer.echo(f"  {datetime.now(UTC):%H:%M:%S}Z {msg}")

    return Backends(
        az=_az,
        opsagent=opsagent,
        gh=tracker.api,
        http_get=http_get,
        fired_alerts=lambda: graph.query(FIRED_ALERTS_KQL),
        health_state=lambda wl, env: read_health_state(
            arm_get, arm_post, subscription, wl, env, hours=2
        ),
        log=log,
    )


def _finish_unfinished(root: Path, every: list[Any]) -> int:
    """Restore after runs that stopped before their own restore (killed, crashed): their
    fault may still be live and their issue open, which would block or confuse the next
    run. Returns how many were finished."""
    from opsagent_agent.e2e import LiveRunner, report_lines, unfinished_runs  # noqa: PLC0415

    by_name = {s.name: s for s in every}
    done = 0
    for path, marker in unfinished_runs(root / ACTIVE):
        s = by_name.get(str(marker.get("scenario")))
        run_id = str(marker.get("run_id") or path.stem)
        if s is None:
            typer.secho(f"unfinished run {run_id}: unknown scenario, left {path}", fg="red")
            continue
        typer.secho(f"unfinished run {run_id} of {s.name}: restoring it first", bold=True)
        backends = _backends(root, root / OUT / run_id)
        runner = LiveRunner(s, backends, run_id, marker_dir=root / ACTIVE)
        state = runner.finish_unfinished(marker)
        for line in report_lines(s, state)[1:]:
            typer.echo(line)
        done += 1
    return done


@app.command("cleanup")
def cleanup() -> None:
    """Restore after live runs that stopped before their own restore (Ctrl+C, a closed
    terminal): undo the fault, close their PRs and issues, redeploy main. `run` does this
    on its own before it starts."""
    root = Path(os.getcwd())
    try:
        done = _finish_unfinished(root, _scenarios(root))
    except RuntimeError as exc:
        fail(exc)
    typer.echo(f"unfinished runs restored: {done}")


def _choose(every: list[Any], names: list[str] | None, *, run_all: bool) -> list[Any]:
    """The scenarios to run, without paused ones (each skipped one is named)."""
    by_name = {s.name: s for s in every}
    if run_all:
        chosen = every
    elif names:
        unknown = [n for n in names if n not in by_name]
        if unknown:
            fail(ValueError(f"unknown scenarios {unknown} (known: {', '.join(by_name)})"))
        chosen = [by_name[n] for n in names]
    else:
        fail(ValueError("name a scenario (opsagent e2e list) or pass --all"))
    for s in chosen:
        if s.paused:
            typer.secho(f"{s.name}: skipped, paused ({s.paused})", fg=typer.colors.YELLOW)
    chosen = [s for s in chosen if not s.paused]
    if not chosen:
        fail(ValueError("every chosen scenario is paused (opsagent e2e list)"))
    return chosen


@app.command("run")
def run(
    names: Annotated[
        list[str] | None, typer.Argument(help="Scenario names (default: all, with --all).")
    ] = None,
    run_all: Annotated[bool, typer.Option("--all", help="Run every scenario, one by one.")] = False,
    keep: Annotated[
        bool,
        typer.Option("--keep", help="Leave the fault, issues and PRs in place (debugging)."),
    ] = False,
    redeploy: Annotated[
        bool,
        typer.Option(
            "--redeploy",
            help="Redeploy main after every scenario (about 6 min each), even when the "
            "targeted restore worked or the agent already redeployed.",
        ),
    ] = False,
) -> None:
    """Run live scenarios: inject the fault, let the agent find and fix it, check the
    result on GitHub, restore. Changes a real dev/test environment and spends model tokens."""
    from opsagent_agent.e2e import LiveRunner, report_lines, write_report  # noqa: PLC0415

    root = Path(os.getcwd())
    every = _scenarios(root)
    chosen = _choose(every, names, run_all=run_all)
    typer.secho(
        "Live scenarios change real Azure resources. Stop `opsagent jobs serve` while they run.",
        fg=typer.colors.YELLOW,
    )
    failed = 0
    out_dir = root / OUT
    if not keep:
        try:
            _finish_unfinished(root, every)
        except RuntimeError as exc:
            fail(exc)
    for s in chosen:
        run_id = new_run_id()
        typer.secho(f"{s.name} ({s.target}) run {run_id}", bold=True)
        try:
            backends = _backends(root, out_dir / run_id)
        except RuntimeError as exc:
            fail(exc)
        runner = LiveRunner(s, backends, run_id, marker_dir=root / ACTIVE, force_redeploy=redeploy)
        state = runner.run(keep=keep)
        for line in report_lines(s, state):
            color = typer.colors.GREEN if state.passed else typer.colors.RED
            typer.secho(line, fg=color if line == report_lines(s, state)[0] else None)
        typer.echo(f"  report: {write_report(out_dir, s, state)}")
        failed += 0 if state.passed else 1
    if failed:
        raise typer.Exit(code=1)
