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

- ``jobs run drift-check --target <wl>/<env>``: the nightly job for one environment, started
  by a resource change made outside the pipeline (opsagent_agent.events).
- ``jobs run wakeup --wake <id>``: a wakeup the agent scheduled for itself
  (``schedule_wakeup``) came due: a read-only run on the same conversation.
- ``jobs run heartbeat`` (hourly): looks in code at what needs attention (wakeups whose
  message was lost, approvals nobody answered) and starts a model run only for a wakeup.
- ``jobs serve`` runs the job catalog (agent-config/jobs.yaml) on its crons and on events
  from the agent-triggers queue until stopped. Once the agent is hosted, the same catalog
  becomes Azure Container Apps jobs (schedule-triggered, and event-driven running
  ``jobs serve --drain``).
"""

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from opsagent_cli.agent import (
    AutoReject,
    change_failed,
    fail,
    load_local_env,
    load_settings,
    new_run_id,
    run_change,
    state_docs,
)

jobs_app = typer.Typer(help="Scheduled jobs, run by hand or by the scheduler.")

REPO_VARIABLES = ("OPSAGENT_OWNER", "OPSAGENT_COST_CENTER", "OPSAGENT_LOCATION")
TRIAGE_HEADING = "### Ops Agent triage"
JOBS = (
    "drift-nightly",
    "drift-check",
    "alert-triage",
    "heartbeat",
    "wakeup",
    "command",
    "goal-review",
    "learning",
)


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


def _scan(root: Path, *, file_issues: bool, only: Sequence[Any] = ()) -> int:
    """Run one scan and print what it found. Returns the number of failed environments."""
    from opsagent_agent.feedback import scan_estate  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker, sync_issues  # noqa: PLC0415

    settings = load_settings(root)
    tracker = IssueTracker(root)
    _repo_variables(tracker)
    scan_id = new_run_id()
    typer.secho(f"scan {scan_id}: sandbox starting", err=True)
    report = scan_estate(settings, root, scan_id, only)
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
        for path, value in f.evidence.items():
            v = cast(dict[str, Any], value) if isinstance(value, dict) else {}
            typer.echo(f"      {path}: {v.get('before')!r} -> {v.get('after')!r}")
    if file_issues:
        result = sync_issues(tracker, report.findings, report.scanned, scan_id)
        for line in result.lines():
            typer.echo(f"  {line}")
    return len(report.errors)


ScanIssuesOpt = Annotated[
    bool,
    typer.Option("--issues/--no-issues", help="File, update and close finding issues."),
]


TargetOpt = Annotated[
    list[str] | None,
    typer.Option("--target", help="Only this workload environment, e.g. pilot/dev (repeatable)."),
]


def _targets(values: list[str] | None) -> list[Any]:
    from opsagent_agent.feedback import parse_target  # noqa: PLC0415

    try:
        return [parse_target(v) for v in values or []]
    except ValueError as exc:
        fail(exc)


def scan(file_issues: ScanIssuesOpt = True, target: TargetOpt = None) -> None:
    """Drift and compliance scan of every workload environment (read-only): what-if of main
    and Azure Policy states, one GitHub issue per finding."""
    root = Path(os.getcwd())
    only = _targets(target)
    try:
        failed = _scan(root, file_issues=file_issues, only=only)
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
    notes = (
        tracker.maintainer_notes(number) if issue.finding and issue.finding.kind != "alert" else []
    )
    request = fix_request(issue, triage, notes)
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


def _fix_all(root: Path, todo: Sequence[Any]) -> int:
    failed = 0
    for issue in todo:
        typer.secho(f"fixing #{issue.number}: {issue.title}", bold=True)
        try:
            _fix(root, issue.number, no_input=True, no_pr=False)
        except Exception as exc:  # one failed fix must not stop the others
            failed += 1
            typer.secho(f"error: fix #{issue.number} failed: {exc}", fg=typer.colors.RED)
    return failed


def _drift(root: Path, max_fixes: int | None, only: Sequence[Any]) -> int:
    """drift-nightly (every environment) or drift-check (``only``): scan, file issues, then
    fix runs for auto-fix findings. Returns the number of failures."""
    from opsagent_agent.feedback import LoopConfig, pick_fixes, pick_target_fixes  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker  # noqa: PLC0415

    failed = _scan(root, file_issues=True, only=only)
    limit = LoopConfig.load(root).max_fix_runs if max_fixes is None else max_fixes
    issues = IssueTracker(root).open_findings()
    if only:
        todo: list[Any] = []
        for t in only:
            todo += pick_target_fixes(issues, t, limit - len(todo))
    else:
        todo = pick_fixes(issues, limit)
    typer.echo(f"fix runs: {len(todo)} (limit {limit})")
    return failed + _fix_all(root, todo)


def _wake_runner(root: Path, settings: Any) -> Any:
    """The read-only run of a wakeup, on the conversation that scheduled it."""
    from opsagent_agent.runtime import open_runtime  # noqa: PLC0415
    from opsagent_cli.agent import run_turn  # noqa: PLC0415

    def run(wake: Any, prompt: str) -> tuple[str, str]:
        run_id = new_run_id()
        with open_runtime(settings, root) as rt:
            for note in rt.notes:
                typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
            answer = run_turn(
                rt,
                prompt,
                wake.thread_key,
                settings,
                True,
                run_id=run_id,
                trigger="wakeup",
                park=True,
            )
        return run_id, answer

    return run


def _wakeup(root: Path, wake_id: str) -> int:
    """One wakeup: claim it, run it, record the answer. Returns 1 when the run failed."""
    from opsagent_agent.state import WAKEUPS  # noqa: PLC0415
    from opsagent_agent.wakeups import WakeupStore, run_wakeup  # noqa: PLC0415

    settings = load_settings(root)
    _, docs = state_docs(root)
    outcome, detail = run_wakeup(WakeupStore(docs[WAKEUPS]), wake_id, _wake_runner(root, settings))
    typer.echo(f"wakeup {wake_id}: {outcome}")
    if outcome == "done":
        typer.echo(detail)
    elif outcome in {"deferred", "failed"}:
        typer.secho(detail, fg=typer.colors.YELLOW if outcome == "deferred" else typer.colors.RED)
    return 1 if outcome == "failed" else 0


def _heartbeat(root: Path) -> int:
    """Hourly: what needs attention, from the state stores alone. A model run starts only
    for an overdue wakeup (at most ``wakeup_max_per_heartbeat``). Returns the failures."""
    from opsagent_agent.state import (  # noqa: PLC0415  # noqa: PLC0415
        CONTROL,
        RUNS,
        THREADS,
        WAKEUPS,
        PauseFlag,
        RunLog,
        ThreadRegistry,
    )
    from opsagent_agent.wakeups import WakeupStore, heartbeat_check  # noqa: PLC0415

    settings, docs = state_docs(root)
    store = WakeupStore(docs[WAKEUPS])
    report = heartbeat_check(
        store,
        RunLog(docs[RUNS]),
        ThreadRegistry(docs[THREADS], timedelta(minutes=settings.thread_lease_minutes)),
        settings,
    )
    for line in report.lines():
        typer.echo(f"heartbeat: {line}")
    if PauseFlag(docs[CONTROL]).state(fresh=True):  # paused after the job started
        return 0
    failed = 0
    for wake in report.overdue[: settings.wakeup_max_per_heartbeat]:
        failed += _wakeup(root, wake.id)
    skipped = len(report.overdue) - settings.wakeup_max_per_heartbeat
    if skipped > 0:
        typer.echo(f"heartbeat: {skipped} more overdue wakeups wait for the next heartbeat")
    return failed


def _command(root: Path, message: str) -> int:
    """A person's command from an issue or PR comment: OPA decides (people.yaml), then it is
    done or answered on the issue. Returns 0 (a refusal is an answer, not a failure)."""
    from opsagent_agent.commands import DONE, decide, from_message  # noqa: PLC0415
    from opsagent_tools.feedback import IssueTracker  # noqa: PLC0415

    cmd = from_message(json.loads(message))
    if cmd is None:
        typer.secho("command message is not well formed; ignored", fg=typer.colors.YELLOW)
        return 0
    tracker = IssueTracker(root)
    head = f"### Ops Agent: `/{cmd.command}` from @{cmd.actor}"
    if cmd.command in {"approve", "reject"}:
        return _answer_approval(root, tracker, cmd, head)
    allowed, reasons = decide(root, cmd)
    typer.echo(f"command /{cmd.command} by {cmd.actor} on {cmd.thread_key}: allowed={allowed}")
    if not allowed:
        tracker.comment(cmd.number, f"{head}\n\nNot done: {'; '.join(reasons) or 'refused'}.")
    elif cmd.command not in DONE:
        tracker.comment(cmd.number, f"{head}\n\nThis command is not available yet.")
    else:
        _do_command(root, tracker, cmd, head)
    return 0


def _answer_approval(root: Path, tracker: Any, cmd: Any, head: str) -> int:
    """``/approve`` or ``/reject`` on a finding issue whose fix run is parked at an approval:
    OPA checks the login's rights for that environment, then the run goes on (or stops) with
    the answer. Returns 1 when resuming failed."""
    from opsagent_agent.commands import decide  # noqa: PLC0415
    from opsagent_agent.state import CONTROL, RUNS, PauseFlag, RunLog, pause_text  # noqa: PLC0415
    from opsagent_cli.agent import resume_run  # noqa: PLC0415

    _, docs = state_docs(root)
    waiting = RunLog(docs[RUNS]).waiting(issue=cmd.number)
    if waiting is None:
        tracker.comment(cmd.number, f"{head}\n\nNo run is waiting for an approval on this issue.")
        return 0
    approval = cast(dict[str, Any], waiting.get("approval") or {})
    environment = str(approval.get("environment") or "") or None
    allowed, reasons = decide(root, cmd, environment)
    typer.echo(
        f"command /{cmd.command} by {cmd.actor} on {cmd.thread_key}: "
        f"environment={environment} allowed={allowed}"
    )
    if not allowed:
        tracker.comment(cmd.number, f"{head}\n\nNot done: {'; '.join(reasons) or 'refused'}.")
        return 0
    paused = PauseFlag(docs[CONTROL]).state(fresh=True)
    if paused:
        tracker.comment(cmd.number, f"{head}\n\nNot done. {pause_text(paused)}")
        return 0
    approve = cmd.command == "approve"
    reason = cmd.args or f"{'approved' if approve else 'rejected'} by @{cmd.actor}"
    try:
        out = resume_run(root, str(waiting["thread_id"]), decision=(approve, reason))
    except Exception as exc:
        tracker.comment(cmd.number, f"{head}\n\nThe run could not go on: {str(exc)[:300]}")
        typer.secho(f"error: resume failed: {exc}", fg=typer.colors.RED)
        return 1
    lines = [head, "", f"{'Approved' if approve else 'Rejected'} for {environment or 'this run'}."]
    lines += ["", out.answer.strip()]
    lines += [f"\nPull request: {u}" for u in out.opened]
    lines += [f"\nRedeploy of {env} started from main." for env in out.dispatched]
    tracker.comment(cmd.number, "\n".join(lines))
    return 0


def _do_command(root: Path, tracker: Any, cmd: Any, head: str) -> None:
    """An allowed /fix, /pause or /resume."""
    from opsagent_agent.state import CONTROL, PauseFlag, pause_text  # noqa: PLC0415

    _, docs = state_docs(root)
    flag = PauseFlag(docs[CONTROL])
    if cmd.command == "pause":
        flag.pause(cmd.args or f"/pause from @{cmd.actor}", f"@{cmd.actor}")
        tracker.comment(cmd.number, f"{head}\n\nPaused. `/resume` or `opsagent resume` undoes it.")
    elif cmd.command == "resume":
        was = flag.state(fresh=True)
        flag.resume(f"@{cmd.actor}")
        tracker.comment(cmd.number, f"{head}\n\n{'Resumed.' if was else 'It was not paused.'}")
    elif paused := flag.state(fresh=True):
        tracker.comment(cmd.number, f"{head}\n\nNot started. {pause_text(paused)}")
    elif cmd.command == "explain":
        tracker.comment(cmd.number, f"{head}\n\n{_explain(root, tracker, cmd)}")
    elif cmd.kind != "issue":
        tracker.comment(cmd.number, f"{head}\n\n`/fix` works on a finding issue, not on a PR.")
    else:
        _fix(root, cmd.number, no_input=True, no_pr=False)  # comments the outcome itself


def _explain(root: Path, tracker: Any, cmd: Any) -> str:
    """Read-only run that explains the issue or PR; the answer goes in the comment."""
    from opsagent_agent.commands import explain_request  # noqa: PLC0415
    from opsagent_agent.runtime import open_runtime  # noqa: PLC0415
    from opsagent_cli.agent import run_turn  # noqa: PLC0415

    issue = tracker.get(cmd.number)
    settings = load_settings(root)
    run_id = new_run_id()
    with open_runtime(settings, root) as rt:
        answer = run_turn(
            rt,
            explain_request(cmd.number, cmd.kind, issue.title, issue.body),
            cmd.thread_key,
            settings,
            True,
            run_id=run_id,
            trigger="command",
            park=True,
        )
    return f"{answer.strip()}\n\n_Run `{run_id}`._"


def _dispatch(  # noqa: PLR0911 - one return per job name
    root: Path,
    name: str,
    *,
    max_fixes: int | None,
    only: Sequence[Any],
    wake: str | None,
    msg: str | None,
) -> int:
    if name == "alert-triage":
        return _alert_triage(root, max_fixes)
    if name == "wakeup":
        return _wakeup(root, str(wake))
    if name == "heartbeat":
        return _heartbeat(root)
    if name == "command":
        return _command(root, str(msg))
    if name == "goal-review":
        from opsagent_cli.goals import run_review  # noqa: PLC0415

        return run_review(root)
    if name == "learning":
        from opsagent_cli.learning import run_learning  # noqa: PLC0415

        return run_learning(root)
    return _drift(root, max_fixes, only if name == "drift-check" else ())


def _refuse_when_paused(root: Path, name: str) -> None:
    """Jobs (scans included, which call no model) do not start while `opsagent pause` is
    set. An unreachable state store does not block them: the runs check again."""
    from opsagent_agent.state import CONTROL, PauseFlag, pause_text  # noqa: PLC0415

    try:
        _, docs = state_docs(root)
        paused = PauseFlag(docs[CONTROL]).state(fresh=True)
    except Exception as exc:
        typer.secho(f"note: pause flag unreadable ({exc}); starting", err=True)
        return
    if paused:
        typer.secho(f"job {name} not started: {pause_text(paused)}", fg=typer.colors.YELLOW)
        raise typer.Exit(code=0)


@jobs_app.command("run")
def run_job(
    name: Annotated[
        str, typer.Argument(help="Job name: drift-nightly, drift-check or alert-triage.")
    ],
    max_fixes: MaxFixesOpt = None,
    target: TargetOpt = None,
    wake: Annotated[
        str | None, typer.Option("--wake", help="wakeup: the id of the wakeup to run.")
    ] = None,
    msg: Annotated[
        str | None, typer.Option("--msg", help="command: the queue message (JSON).")
    ] = None,
) -> None:
    """Run a job now. drift-nightly: scan every workload environment, then fix runs for
    auto-fix findings. drift-check --target <wl>/<env>: the same for one environment (what a
    resource change event starts). alert-triage: fired alerts become issues, each gets a
    triage comment, and a fix run when the cause is in the workload's Bicep (dev and test).
    wakeup --wake <id>: a read-only follow-up run the agent asked for. heartbeat: hourly check
    in code for what needs attention; it starts a run only for an overdue wakeup.
    goal-review: daily; measures the goals, rewrites the "Goal status" issue and reviews what is
    off target (read-only model runs, at most two).
    learning: nightly; run outcomes, reflection on finished runs (cheap model, at most five),
    lesson consolidation, and on Mondays the "Agent learning" issue.
    command --msg <json>: a /fix, /pause or /resume from a GitHub comment (the event job passes
    the queue message); OPA checks the login against people.yaml first."""
    if name not in JOBS:
        fail(ValueError(f"unknown job {name!r} (known: {', '.join(JOBS)})"))
    only = _targets(target)
    if name == "drift-check" and not only:
        fail(ValueError("drift-check needs --target <workload>/<env>"))
    if name == "wakeup" and not wake:
        fail(ValueError("wakeup needs --wake <id>"))
    if name == "command" and not msg:
        fail(ValueError("command needs --msg <queue message>"))
    root = Path(os.getcwd())
    if name != "command":  # /resume has to work while paused; the command checks itself
        _refuse_when_paused(root, name)
    typer.echo(f"job {name} started {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC")
    try:
        failed = _dispatch(root, name, max_fixes=max_fixes, only=only, wake=wake, msg=msg)
    except Exception as exc:
        if change_failed(exc) or isinstance(exc, RuntimeError):
            fail(exc)
        raise
    if failed:
        raise typer.Exit(code=1)


def _launch(job: Any, log_path: Path, args: Sequence[str] = ()) -> subprocess.Popen[bytes]:
    """Run ``opsagent jobs run <name> [args]`` with this interpreter, output appended to
    the log."""
    with log_path.open("ab") as out:
        return subprocess.Popen(  # noqa: S603 - fixed command, job name from the catalog
            [sys.executable, "-m", "opsagent_cli.main", *job.command(args)[1:]],
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )


def _open_queue(root: Path, jobs: Sequence[Any], log: Any) -> Any:
    """The agent-triggers queue, when a job runs on events and Service Bus is configured."""
    if not any(j.event for j in jobs):
        return None
    settings = load_settings(root)
    if not settings.servicebus_namespace:
        log("events: OPSAGENT_SERVICEBUS_NAMESPACE not set (scripts/local-env.sh); crons only")
        return None
    from opsagent_agent.events import QueueSource  # noqa: PLC0415
    from opsagent_graph.sync.azure import credential  # noqa: PLC0415

    log(f"events: listening on {settings.servicebus_namespace}/{settings.servicebus_queue}")
    return QueueSource(settings.servicebus_namespace, settings.servicebus_queue, credential())


class EventRouter:
    """Queue messages -> scheduler requests: an alert asks for the job with ``event: alert``
    now; changes are debounced per workload environment, then ask for the job with
    ``event: resource-change`` with ``--target <workload>/<env>``."""

    def __init__(self, jobs: Sequence[Any], sched: Any, log: Callable[[str], None]) -> None:
        from opsagent_agent.events import Debouncer  # noqa: PLC0415

        self.by_event = {str(j.event): j for j in jobs if j.event}
        self.sched = sched
        self.log = log
        self.debounce = Debouncer()

    def route(self, messages: Sequence[str], now: datetime) -> None:
        from opsagent_agent.events import parse_message  # noqa: PLC0415

        for body in messages:
            ev = parse_message(body)
            where = f" {ev.target.workload}/{ev.target.environment}" if ev.target else ""
            change_job = self.by_event.get("resource-change")
            alert_job = self.by_event.get("alert")
            wake_job = self.by_event.get("wakeup")
            command_job = self.by_event.get("command")
            if ev.kind == "change" and change_job is not None and ev.target is not None:
                self.log(f"event change{where}: {ev.detail}")
                self.debounce.add(ev.target, now)
            elif ev.kind == "alert" and alert_job is not None:
                self.log(f"event alert{where}: {ev.detail}")
                self.sched.request(alert_job.name)
            elif ev.kind == "wakeup" and wake_job is not None:
                self.log(f"event {ev.detail}")
                self.sched.request(wake_job.name, ["--wake", ev.wake_id])
            elif ev.kind == "command" and command_job is not None and ev.command is not None:
                from opsagent_agent.commands import envelope  # noqa: PLC0415

                self.log(f"event {ev.detail} on {ev.command.thread_key}")
                self.sched.request(command_job.name, ["--msg", envelope(ev.command)])
            else:
                self.log(f"event ignored{where}: {ev.detail}")

    def flush(self, now: datetime, *, now_all: bool = False) -> None:
        job = self.by_event.get("resource-change")
        for t in self.debounce.ready(now, flush=now_all):
            if job is not None:
                self.sched.request(job.name, ["--target", f"{t.workload}/{t.environment}"])


@jobs_app.command("serve")
def serve(
    once: Annotated[
        bool, typer.Option("--once", help="Check the schedule once and exit (for testing).")
    ] = False,
    drain: Annotated[
        bool,
        typer.Option(
            "--drain",
            help="Run what the queued events ask for, wait for those runs, and exit (no "
            "schedules). The command of an event-driven Container Apps job.",
        ),
    ] = False,
) -> None:
    """Run the jobs in agent-config/jobs.yaml until stopped with Ctrl+C: on their crons
    (UTC), and on events from the agent-triggers queue (resource changes, fired alerts) when
    Service Bus is configured. Each run is `opsagent jobs run <name>` in its own process,
    logged to .opsagent/logs/<job>-<date>.log. A job never runs twice at once."""
    from opsagent_agent.jobs import CATALOG, CronError, Scheduler, load_jobs  # noqa: PLC0415

    root = Path(os.getcwd())
    load_local_env(root)
    if not drain and os.environ.get("OPSAGENT_JOBS_HOST", "local") == "azure":
        fail(
            RuntimeError(
                "the jobs run in Azure (OPSAGENT_JOBS_HOST=azure), so serving them here would "
                "run each one twice; use `opsagent jobs run <name>` for a one-off run"
            )
        )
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
    router = EventRouter(jobs, sched, log)
    for job in jobs:
        when = [f"cron '{job.cron.expr}' UTC"] if job.cron else []
        when += [f"on {job.event}"] if job.event else []
        log(f"{job.name}: {', '.join(when)}, timeout {job.timeout_minutes} min")
    queue = None if once else _open_queue(root, jobs, log)
    if drain and queue is None:
        fail(RuntimeError("--drain needs a job with event: and OPSAGENT_SERVICEBUS_NAMESPACE"))
    try:
        if drain:
            _drain(queue, router, sched, log)
        else:
            _serve(queue, router, sched, log, once=once)
    except KeyboardInterrupt:
        pass
    finally:
        if queue is not None:
            queue.close()
        if not once and not drain:
            sched.stop()


def _serve(queue: Any, router: EventRouter, sched: Any, log: Any, *, once: bool) -> None:
    while True:
        now = datetime.now(UTC)
        router.flush(now)
        sched.tick(now)
        if once:
            return
        wait = 60 - datetime.now(UTC).second + 1
        if queue is None:
            time.sleep(wait)
            continue
        try:
            msgs = queue.receive(max_wait=wait)
        except Exception as exc:  # a queue outage must not stop the schedules
            log(f"events: receive failed ({exc}); retrying next minute")
            time.sleep(wait)
            continue
        router.route(msgs, datetime.now(UTC))


def _drain(queue: Any, router: EventRouter, sched: Any, log: Any) -> None:
    while msgs := queue.receive(max_wait=10):
        router.route(msgs, datetime.now(UTC))
    router.flush(datetime.now(UTC), now_all=True)
    while not sched.idle:
        sched.tick(datetime.now(UTC))
        time.sleep(5)
    log("drain: done")
