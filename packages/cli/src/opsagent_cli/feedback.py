"""Feedback loop commands (M5): ``opsagent scan``, ``opsagent fix <issue>`` and
``opsagent jobs run drift-nightly|alert-triage``.

- ``scan`` what-ifs main against every workload environment and reads Azure Policy states,
  as the agent's own identity (read-only), and files one GitHub issue per finding.
- ``fix`` starts a change run on one finding issue: the agent either changes the Bicep (a
  pull request that closes the issue) or redeploys main to restore the resource.
- ``jobs run drift-nightly`` is the nightly job: a scan, then fix runs for the oldest
  findings the policy lets the agent fix on its own (``feedback_loop`` in
  policies/data/config.yaml).
- ``jobs run alert-triage`` (every 10 minutes): fired Azure Monitor alerts on workload
  resource groups become issues; each gets a read-only triage comment, and a fix run when
  the triage puts the cause in the workload's Bicep (dev and test only).

- ``jobs serve`` runs the job catalog (agent-config/jobs.yaml) on its crons until stopped.
  Once the agent is hosted, the same catalog becomes Azure Container Apps scheduled jobs.
"""

import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from opsagent_cli.agent import (
    AutoReject,
    change_failed,
    fail,
    load_settings,
    new_run_id,
    run_change,
)

jobs_app = typer.Typer(help="Scheduled jobs, run by hand or by the scheduler.")

REPO_VARIABLES = ("OPSAGENT_OWNER", "OPSAGENT_COST_CENTER", "OPSAGENT_LOCATION")
TRIAGE_HEADING = "### Ops Agent triage"
JOBS = ("drift-nightly", "alert-triage")


def _repo_variables(tracker: Any) -> None:
    """The pipeline deploys with these repo variables (tags, region); the scan must use the
    same values, or every resource shows up as tag drift. Values already in the environment
    win; unset repo variables keep the .bicepparam defaults, as in the pipeline."""
    from opsagent_tools.feedback import IssueError  # noqa: PLC0415

    for name in REPO_VARIABLES:
        if os.environ.get(name):
            continue
        try:
            value = tracker.api(f"repos/{{owner}}/{{repo}}/actions/variables/{name}")
        except IssueError:
            continue
        found = cast(dict[str, Any], value).get("value") if isinstance(value, dict) else None
        if found:
            os.environ[name] = str(found)


def _scan(root: Path, *, file_issues: bool) -> int:
    """Run one scan and print what it found. Returns the number of failed environments."""
    from opsagent_agent.feedback import scan_estate  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker, sync_issues  # noqa: PLC0415

    settings = load_settings(root)
    tracker = IssueTracker(root)
    _repo_variables(tracker)
    scan_id = new_run_id()
    typer.secho(f"scan {scan_id}: sandbox starting", err=True)
    report = scan_estate(settings, root, scan_id)
    for note in report.notes:
        typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
    for err in report.errors:
        typer.secho(f"error: {err}", fg=typer.colors.RED, err=True)
    scanned = sorted({f"{w}-{e}" for _, w, e in report.scanned})
    typer.echo(f"scanned: {', '.join(scanned) or 'nothing'}")
    typer.echo(f"findings: {len(report.findings)}")
    for f in report.findings:
        fix = "auto-fix" if f.auto_fix else "for a person"
        props = f" {', '.join(f.properties[:4])}" if f.properties else ""
        typer.echo(
            f"  {f.kind}/{f.klass} {f.workload}-{f.environment} {f.resource_name}{props} ({fix})"
        )
    if file_issues:
        result = sync_issues(tracker, report.findings, report.scanned, scan_id)
        for line in result.lines():
            typer.echo(f"  {line}")
    return len(report.errors)


ScanIssuesOpt = Annotated[
    bool,
    typer.Option("--issues/--no-issues", help="File, update and close finding issues."),
]


def scan(file_issues: ScanIssuesOpt = True) -> None:
    """Drift and compliance scan of every workload environment (read-only): what-if of main
    and Azure Policy states, one GitHub issue per finding."""
    root = Path(os.getcwd())
    try:
        failed = _scan(root, file_issues=file_issues)
    except Exception as exc:
        if change_failed(exc) or isinstance(exc, RuntimeError):
            fail(exc)
        raise
    if failed:
        raise typer.Exit(code=1)


def _fix(root: Path, number: int, *, no_input: bool, no_pr: bool) -> None:
    from opsagent_tools.feedback import (  # noqa: PLC0415
        FIX_STARTED_LABEL,
        IssueTracker,
        fix_request,
    )

    tracker = IssueTracker(root)
    issue = tracker.get(number)
    triage = "\n\n".join(c for c in tracker.comments(number) if c.startswith(TRIAGE_HEADING))
    request = fix_request(issue, triage)
    if not no_pr:
        tracker.add_labels(number, [FIX_STARTED_LABEL])
    out = run_change(root, request, no_input=no_input, no_pr=no_pr, issue=number, trigger="issue")
    typer.echo(out.answer)
    for url in out.opened:
        typer.secho(f"pull request: {url}", fg=typer.colors.GREEN, err=True)
    for note in out.teardown:
        typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
    if no_pr:
        return
    lines = [f"### Ops Agent fix run `{out.run_id}`", "", out.answer.strip()]
    lines += [f"\nPull request: {u}" for u in out.opened]
    lines += [f"\nRedeploy of {env} started from main." for env in out.dispatched]
    if not out.opened and not out.dispatched:
        lines.append("\nNo pull request or redeploy: a person needs to decide on this one.")
    tracker.comment(number, "\n".join(lines))


def fix(
    issue: Annotated[int, typer.Argument(help="Finding issue number.")],
    no_input: AutoReject = False,
    no_pr: Annotated[
        bool, typer.Option("--no-pr", help="Verify and render, change nothing on GitHub.")
    ] = False,
) -> None:
    """Fix one finding issue: change the Bicep through a pull request that closes it, or
    redeploy main to restore the resource (the agent decides, with evidence)."""
    root = Path(os.getcwd())
    try:
        _fix(root, issue, no_input=no_input, no_pr=no_pr)
    except Exception as exc:
        from opsagent_tools.feedback import IssueError  # noqa: PLC0415

        if change_failed(exc) or isinstance(exc, IssueError):
            fail(exc)
        raise


MaxFixesOpt = Annotated[
    int | None,
    typer.Option("--max-fixes", help="Fix runs after the scan (default: feedback_loop config)."),
]


def _triage(root: Path, issue: Any) -> str:
    """Read-only triage run on one alert issue; posts its answer as a comment."""
    import uuid  # noqa: PLC0415

    from opsagent_agent.feedback import triage_request  # noqa: PLC0415
    from opsagent_agent.runtime import open_runtime  # noqa: PLC0415
    from opsagent_cli.agent import run_turn  # noqa: PLC0415
    from opsagent_tools.feedback import TRIAGED_LABEL, IssueTracker  # noqa: PLC0415

    settings = load_settings(root)
    request = triage_request(issue)
    run_id = new_run_id()
    with open_runtime(settings, root) as rt:
        answer = run_turn(
            rt, request, str(uuid.uuid4()), settings, True, run_id=run_id, trigger="alert"
        )
    tracker = IssueTracker(root)
    tracker.comment(issue.number, f"{TRIAGE_HEADING} (run `{run_id}`)\n\n{answer.strip()}")
    tracker.add_labels(issue.number, [TRIAGED_LABEL])
    return answer


def _alert_triage(root: Path, max_fixes: int | None) -> int:
    """Poll fired alerts, file or refresh their issues, triage, and start fix runs where the
    triage puts the cause in the workload's Bicep. Returns the number of failures."""
    from opsagent_agent.feedback import LoopConfig, cause_in_bicep, fired_alerts  # noqa: PLC0415
    from opsagent_graph.sync.azure import ResourceGraph, credential  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker, sync_alerts  # noqa: PLC0415

    settings = load_settings(root)
    if not settings.subscription_id:
        raise RuntimeError("AZURE_SUBSCRIPTION_ID is not set (run scripts/local-env.sh)")
    cfg = LoopConfig.load(root)
    run_id = new_run_id()
    alerts = fired_alerts(ResourceGraph(credential(), settings.subscription_id).query)
    todo = sync_alerts(IssueTracker(root), alerts, run_id)
    typer.echo(f"fired alerts: {len(alerts)}, to triage: {len(todo)}")
    fixes_left = cfg.max_fix_runs if max_fixes is None else max_fixes
    failed = 0
    for issue in todo[: cfg.max_triage_runs]:
        typer.secho(f"triage #{issue.number}: {issue.title}", bold=True)
        try:
            answer = _triage(root, issue)
            f = issue.finding
            if (
                cause_in_bicep(answer)
                and f is not None
                and f.environment in cfg.auto_fix_environments
                and fixes_left > 0
            ):
                fixes_left -= 1
                typer.secho(f"fixing #{issue.number}: cause is in Bicep", bold=True)
                _fix(root, issue.number, no_input=True, no_pr=False)
        except Exception as exc:  # one failure must not stop the others
            failed += 1
            typer.secho(f"error: #{issue.number} failed: {exc}", fg=typer.colors.RED)
    return failed


@jobs_app.command("run")
def run_job(
    name: Annotated[str, typer.Argument(help="Job name: drift-nightly or alert-triage.")],
    max_fixes: MaxFixesOpt = None,
) -> None:
    """Run a scheduled job now. drift-nightly: scan, then fix runs for auto-fix findings.
    alert-triage: fired alerts become issues, each gets a triage comment, and a fix run
    when the cause is in the workload's Bicep (dev and test)."""
    if name not in JOBS:
        fail(ValueError(f"unknown job {name!r} (known: {', '.join(JOBS)})"))
    root = Path(os.getcwd())
    typer.echo(f"job {name} started {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC")
    if name == "alert-triage":
        try:
            failed = _alert_triage(root, max_fixes)
        except Exception as exc:
            if change_failed(exc) or isinstance(exc, RuntimeError):
                fail(exc)
            raise
        if failed:
            raise typer.Exit(code=1)
        return
    from opsagent_agent.feedback import LoopConfig, pick_fixes  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker  # noqa: PLC0415

    try:
        failed = _scan(root, file_issues=True)
        limit = LoopConfig.load(root).max_fix_runs if max_fixes is None else max_fixes
        todo = pick_fixes(IssueTracker(root).open_findings(), limit)
    except Exception as exc:
        if change_failed(exc) or isinstance(exc, RuntimeError):
            fail(exc)
        raise
    typer.echo(f"fix runs: {len(todo)} (limit {limit})")
    for issue in todo:
        typer.secho(f"fixing #{issue.number}: {issue.title}", bold=True)
        try:
            _fix(root, issue.number, no_input=True, no_pr=False)
        except Exception as exc:  # one failed fix must not stop the others
            failed += 1
            typer.secho(f"error: fix #{issue.number} failed: {exc}", fg=typer.colors.RED)
    if failed:
        raise typer.Exit(code=1)


def _launch(job: Any, log_path: Path) -> subprocess.Popen[bytes]:
    """Run ``opsagent jobs run <name>`` with this interpreter, output appended to the log."""
    with log_path.open("ab") as out:
        return subprocess.Popen(  # noqa: S603 - fixed command, job name from the catalog
            [sys.executable, "-m", "opsagent_cli.main", *job.command[1:]],
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )


@jobs_app.command("serve")
def serve(
    once: Annotated[
        bool, typer.Option("--once", help="Check the schedule once and exit (for testing).")
    ] = False,
) -> None:
    """Run the jobs in agent-config/jobs.yaml on their crons (UTC) until stopped with Ctrl+C.
    Each run is `opsagent jobs run <name>` in its own process, logged to
    .opsagent/logs/<job>-<date>.log. A job still running at its next slot skips that slot."""
    from opsagent_agent.jobs import CATALOG, CronError, Scheduler, load_jobs  # noqa: PLC0415

    root = Path(os.getcwd())
    try:
        jobs = load_jobs(root / CATALOG)
    except (OSError, CronError) as exc:
        fail(exc)
    unknown = [j.name for j in jobs if j.name not in JOBS]
    if unknown:
        fail(ValueError(f"{CATALOG}: unknown jobs {unknown} (known: {', '.join(JOBS)})"))

    def log(msg: str) -> None:
        typer.echo(f"{datetime.now(UTC):%Y-%m-%d %H:%M:%S}Z {msg}")

    sched = Scheduler(
        jobs,
        state_path=root / ".opsagent" / "jobs-state.json",
        log_dir=root / ".opsagent" / "logs",
        launch=_launch,
        log=log,
    )
    for job in jobs:
        log(f"{job.name}: cron '{job.cron.expr}' UTC, timeout {job.timeout_minutes} min")
    try:
        while True:
            sched.tick(datetime.now(UTC))
            if once:
                break
            time.sleep(60 - datetime.now(UTC).second + 1)
    except KeyboardInterrupt:
        pass
    finally:
        if not once:
            sched.stop()
