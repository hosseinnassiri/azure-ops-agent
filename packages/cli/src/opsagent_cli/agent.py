"""``opsagent ask``, ``opsagent chat`` and ``opsagent change``: run the agent in this process
(local-first). ``change`` gives the agent a worktree, a Docker code sandbox and the change
tools, so it can author, verify and open a pull request (M3).

Approvals: when OPA requires one (prd), or a tool is on the always-ask list, the run
pauses and the CLI asks you. Runs and their checkpoints live in Postgres or Cosmos DB
(``OPSAGENT_STATE_BACKEND``), so ``--thread`` continues an earlier conversation, and with
``--park`` an approval waits for ``opsagent runs continue <thread>`` instead of being
rejected. Every run leases its thread, leaves a run record and a transcript, and stops when
``opsagent pause`` is set.
"""

import json
import os
import secrets
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, NoReturn, cast

import typer
from dotenv import load_dotenv

from opsagent_core import ModelRole, Settings

ThreadOpt = Annotated[
    str | None, typer.Option("--thread", "-t", help="Continue this conversation.")
]
AutoReject = Annotated[
    bool, typer.Option("--no-input", help="Reject approvals instead of asking (scripts).")
]
ParkOpt = Annotated[
    bool,
    typer.Option(
        "--park",
        help="With --no-input: leave approvals waiting (resume with `opsagent runs continue "
        "<thread>`) instead of rejecting them. Needs durable state (Postgres or Cosmos DB).",
    ),
]


# The agent stack (LangGraph, deepagents, Azure SDKs) takes seconds to import, so it is
# imported inside the commands: ``--help`` and configuration errors stay instant.


class SetupError(Exception):
    """Something the user fixes by configuration; printed as one line, no traceback."""


def _setup_error(exc: Exception) -> bool:
    if isinstance(exc, SetupError):
        return True
    from psycopg_pool import PoolTimeout  # noqa: PLC0415

    from opsagent_agent.budget import BudgetExceededError  # noqa: PLC0415
    from opsagent_agent.models import ModelConfigError  # noqa: PLC0415
    from opsagent_agent.state import StateError  # noqa: PLC0415

    return isinstance(exc, ModelConfigError | PoolTimeout | BudgetExceededError | StateError)


def load_local_env(root: Path) -> None:
    """Put local/.env into the process environment (without overriding it) so Azure
    (AZURE_CLIENT_ID, certificate) and Langfuse SDKs that read os.environ find it."""
    for name in ("local/.env", ".env"):
        path = root / name
        if path.is_file():
            load_dotenv(path, override=False)


def _ask_approval(value: Mapping[str, Any], no_input: bool) -> tuple[bool, str]:
    typer.secho("\napproval needed", fg=typer.colors.YELLOW, bold=True)
    typer.echo(json.dumps(value, indent=2, default=str))
    if no_input:
        return False, "--no-input"
    ok = typer.confirm("Approve?", default=False)
    reason = "" if ok else typer.prompt("Reason", default="rejected in CLI")
    return ok, reason


def answer_for(value: Any, no_input: bool, decision: tuple[bool, str] | None = None) -> Any:
    """Resume value for one interrupt: OPA approvals and deepagents' always-ask tools.
    ``decision`` (approved, reason) answers without asking: ``/approve`` and ``/reject``."""
    data = cast(Mapping[str, Any], value if isinstance(value, Mapping) else {"request": value})
    ok, reason = decision if decision is not None else _ask_approval(data, no_input)
    if "action_requests" in data:  # deepagents HumanInTheLoopMiddleware
        n = len(cast(list[Any], data["action_requests"]))
        verdict = {"type": "approve"} if ok else {"type": "reject", "message": reason}
        return {"decisions": [verdict] * n}
    return {"decision": "approve"} if ok else {"decision": "reject", "reason": reason}


def _print_update(update: Mapping[str, Any]) -> None:
    for node, change in update.items():
        if node == "__interrupt__" or not isinstance(change, Mapping):
            continue
        for msg in cast(list[Any], cast(Mapping[str, Any], change).get("messages") or []):
            calls = cast(list[dict[str, Any]], getattr(msg, "tool_calls", None) or [])
            for call in calls:
                args = json.dumps(call.get("args"), default=str)
                typer.secho(f"  -> {call['name']} {args[:160]}", fg=typer.colors.BRIGHT_BLACK)


def _kind(change_session: Any) -> str:
    if change_session is None:
        return "qa"
    return "design" if change_session.ctx.design else "change"


def _tracking(rt: Any, settings: Settings, run_id: str, thread_id: str, trigger: str) -> Any:
    """Lease, run record and transcript for this turn (opsagent_agent.state), if wired."""
    state_store = getattr(rt, "state", None)
    if state_store is None:
        return nullcontext(None)
    from opsagent_agent.state import track_run  # noqa: PLC0415

    return track_run(
        state_store,
        run_id=run_id,
        thread_id=thread_id,
        trigger=trigger,
        requester=settings.requester,
        kind=_kind(getattr(rt, "change", None)),
        issue=getattr(getattr(getattr(rt, "change", None), "ctx", None), "issue", None),
    )


def _can_park(rt: Any) -> bool:
    state_store = getattr(rt, "state", None)
    if state_store is not None and state_store.backend != "memory":
        return True
    typer.secho(
        "note: --park needs durable state (Postgres or Cosmos DB); approvals are rejected",
        fg=typer.colors.YELLOW,
        err=True,
    )
    return False


def _drive(
    rt: Any, payload: Any, config: Mapping[str, Any], no_input: bool, park: bool
) -> tuple[Any, bool]:
    """Stream the graph until it ends, or until it pauses for approval and ``park`` says
    to leave it waiting. Returns the final graph state and whether it was parked."""
    from langgraph.types import Command  # noqa: PLC0415

    while True:
        for update in rt.graph.stream(payload, config, stream_mode="updates"):
            _print_update(cast(Mapping[str, Any], update))
        state = rt.graph.get_state(config)
        if not state.interrupts:
            return state, False
        if park:
            for i in state.interrupts:
                typer.secho("\napproval waiting", fg=typer.colors.YELLOW, bold=True)
                typer.echo(json.dumps(i.value, indent=2, default=str))
            return state, True
        payload = Command(resume={i.id: answer_for(i.value, no_input) for i in state.interrupts})


def _first_payload(
    rt: Any,
    text: str | None,
    config: Mapping[str, Any],
    no_input: bool,
    decision: tuple[bool, str] | None = None,
) -> Any:
    if text is not None:
        return {"messages": [{"role": "user", "content": text}]}
    from langgraph.types import Command  # noqa: PLC0415

    pending = list(rt.graph.get_state(config).interrupts)
    if not pending:
        thread = config["configurable"]["thread_id"]
        raise SetupError(f"thread {thread} is not waiting for an approval")
    return Command(resume={i.id: answer_for(i.value, no_input, decision) for i in pending})


def _approval_of(interrupts: Sequence[Any]) -> dict[str, Any] | None:
    """What a parked run waits for, in a form the run record can hold."""
    for i in interrupts:
        value = getattr(i, "value", None)
        if isinstance(value, Mapping):
            data = cast(Mapping[str, Any], value)
            return {
                k: data.get(k) for k in ("tool", "environment", "args", "reasons") if k in data
            } or {"request": "approval"}
    return None


def run_turn(
    rt: Any,
    text: str | None,
    thread_id: str,
    settings: Settings,
    no_input: bool,
    *,
    run_id: str | None = None,
    trigger: str = "chat",
    park: bool = False,
    decision: tuple[bool, str] | None = None,
) -> str:
    """One turn on ``thread_id``. ``text`` None answers the approvals the thread is waiting
    on (``opsagent runs continue``, or ``decision`` for ``/approve`` and ``/reject``). ``park``
    (with ``no_input``) leaves approvals waiting instead of rejecting them, when the run state
    is durable (or ``park_approvals`` is set: the jobs in Azure)."""
    run_id = run_id or str(uuid.uuid4())
    change_session = getattr(rt, "change", None)
    config: dict[str, Any] = {
        "configurable": {"thread_id": thread_id},
        "metadata": {"run_id": run_id, "trigger": trigger, "requester": settings.requester},
        "callbacks": list(rt.tracer.callbacks(run_id, {"thread": thread_id})),
        # A change run (author, verifier with retries, PR) takes many more steps than Q&A.
        "recursion_limit": 400 if change_session is not None else 150,
    }
    if change_session is not None:
        change_session.ctx.trace_url = rt.tracer.trace_url(run_id)
    meter = getattr(rt, "meter", None)
    if meter is not None:
        meter.run_id, meter.trigger = run_id, trigger
        if change_session is None:
            meter.start_turn()
    park = (park or settings.park_approvals) and no_input and _can_park(rt)
    with _tracking(rt, settings, run_id, thread_id, trigger) as tracked:
        payload = _first_payload(rt, text, config, no_input, decision)
        state, parked = _drive(rt, payload, config, no_input, park)
        messages = cast(list[Any], state.values.get("messages") or [])
        last: Any = messages[-1] if messages else None
        answer = str(getattr(last, "text", "") or last.content) if last is not None else ""
        if parked:
            answer = (
                f"{answer}\n\nWaiting for approval. Comment `/approve` or `/reject` on the "
                f"issue, or continue with: opsagent runs continue {thread_id}"
            ).strip()
        if tracked is not None:
            tracked.record.status = "waiting" if parked else "done"
            if parked:
                tracked.record.approval = _approval_of(state.interrupts)
            tracked.record.answer = answer
            tracked.record.prs = list(
                getattr(getattr(getattr(rt, "change", None), "ctx", None), "opened", [])
            )
            tracked.messages = messages
            if meter is not None:
                tracked.record.tokens = meter.tokens
                tracked.record.cost = round(meter.cost, 4)
    if meter is not None:
        typer.secho(f"usage: {meter.summary()}", fg=typer.colors.BRIGHT_BLACK, err=True)
    url = rt.tracer.trace_url(run_id)
    return answer + (f"\n\ntrace: {url}" if url else "")


def fail(exc: Exception) -> NoReturn:
    typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1) from exc


def load_settings(root: Path) -> Settings:
    load_local_env(root)
    settings = Settings()
    uses_foundry = any(
        settings.models.for_role(role).startswith("azure_openai:") for role in ModelRole
    )
    if uses_foundry and settings.foundry_endpoint is None:
        raise SetupError(
            "OPSAGENT_FOUNDRY_ENDPOINT is not set: deploy infra/agent-lz, then run "
            "scripts/local-env.sh"
        )
    return settings


def _open(root: Path) -> tuple[Settings, Any]:
    settings = load_settings(root)
    from opsagent_agent.runtime import open_runtime  # noqa: PLC0415

    return settings, open_runtime(settings, root)


def new_run_id() -> str:
    """Short, sortable and safe in branch, container and stack names."""
    return datetime.now(UTC).strftime("%Y%m%d-%H%M") + "-" + secrets.token_hex(2)


def ask(
    question: Annotated[str, typer.Argument(help="What to ask the agent.")],
    thread: ThreadOpt = None,
    no_input: AutoReject = False,
    park: ParkOpt = False,
) -> None:
    """Ask the agent one question and print the answer."""
    root = Path(os.getcwd())
    thread_id = thread or str(uuid.uuid4())
    try:
        settings, cm = _open(root)
        with cm as rt:
            for note in rt.notes:
                typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
            typer.echo(run_turn(rt, question, thread_id, settings, no_input, park=park))
    except Exception as exc:
        if _setup_error(exc):
            fail(exc)
        raise
    typer.secho(f"thread: {thread_id}", fg=typer.colors.BRIGHT_BLACK, err=True)


def chat(thread: ThreadOpt = None) -> None:
    """Talk to the agent until you type exit."""
    root = Path(os.getcwd())
    thread_id = thread or str(uuid.uuid4())
    try:
        settings, cm = _open(root)
        with cm as rt:
            for note in rt.notes:
                typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
            typer.secho(f"thread {thread_id}. Type exit to leave.", fg=typer.colors.BRIGHT_BLACK)
            while True:
                text = typer.prompt("you", prompt_suffix="> ").strip()
                if text.lower() in {"exit", "quit"}:
                    break
                typer.echo(run_turn(rt, text, thread_id, settings, no_input=False))
    except Exception as exc:
        if _setup_error(exc):
            fail(exc)
        raise


KeepOpt = Annotated[
    bool,
    typer.Option(
        "--keep",
        help="Keep the worktree under .opsagent/ and the sandbox stack after the run "
        "(the stack is still deleted when it expires).",
    ),
]
NoPrOpt = Annotated[
    bool,
    typer.Option("--no-pr", help="Verify in the sandbox, print the PR instead of opening it."),
]
BaseOpt = Annotated[
    str | None,
    typer.Option("--base", help="Start from origin/<branch> instead of main (trials)."),
]


@dataclass
class ChangeOutcome:
    run_id: str
    answer: str
    opened: list[str] = field(default_factory=list[str])
    dry_run_body: str | None = None
    dispatched: list[str] = field(default_factory=list[str])
    teardown: list[str] = field(default_factory=list[str])
    design_checks: dict[str, Any] = field(default_factory=dict[str, Any])
    """Design runs: design.yaml path -> its latest passing design_check result."""
    design_files: dict[str, str] = field(default_factory=dict[str, str])
    """Design runs: workloads/<name>/design/* as the run left them (repo-relative path)."""


def _design_files(worktree: Path) -> dict[str, str]:
    return {
        p.relative_to(worktree).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(worktree.glob("workloads/*/design/*"))
        if p.is_file() and p.suffix in {".yaml", ".md"}
    }


def run_change(
    root: Path,
    request: str,
    *,
    no_input: bool,
    keep: bool = False,
    no_pr: bool = False,
    base: str | None = None,
    issue: int | None = None,
    trigger: str = "chat",
    design: bool = False,
    follow_up: Callable[[str], str | None] | None = None,
) -> ChangeOutcome:
    """One change run (M3), a fix run on a finding issue (M5) when ``issue`` is set, or a
    design run (M6) when ``design`` is set. ``follow_up`` makes the run a conversation: after
    each answer that opened no pull request it is asked for the user's reply (None ends).
    Raises on setup problems; the commands turn those into one-line errors."""
    run_id = new_run_id()
    settings = load_settings(root)
    if base:
        settings = settings.model_copy(update={"change_base": base})
    from opsagent_agent.runtime import open_change_session, open_runtime  # noqa: PLC0415

    typer.secho(f"run {run_id}: worktree, sandbox and agent starting", err=True)
    outcome = ChangeOutcome(run_id=run_id, answer="")
    with (
        open_change_session(
            settings, root, run_id, keep=keep, dry_run=no_pr, issue=issue, design=design
        ) as session,
        open_runtime(settings, root, change=session) as rt,
    ):
        outcome.teardown = session.ctx.teardown_notes  # filled when the session closes
        for note in rt.notes:
            typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
        text: str | None = request
        while text:
            outcome.answer = run_turn(
                rt, text, run_id, settings, no_input, run_id=run_id, trigger=trigger
            )
            if follow_up is None or session.ctx.opened:
                break
            text = follow_up(outcome.answer)
        outcome.opened = list(session.ctx.opened)
        outcome.dry_run_body = session.ctx.dry_run_body
        outcome.dispatched = list(session.ctx.dispatched)
        if design:
            outcome.design_checks = dict(session.ctx.design_checks)
            outcome.design_files = _design_files(session.ctx.workspace.path)
    return outcome


def resume_run(root: Path, thread: str, *, decision: tuple[bool, str] | None) -> "ChangeOutcome":
    """Answer the approval a parked run waits for and let it go on (M10 slice 3c). With
    ``decision`` (approved, reason) nobody is asked: ``/approve`` and ``/reject``; without it
    the approval is asked on the terminal (``opsagent runs continue``). A parked change or
    fix run is resumed in a fresh worktree of main and a new sandbox: its history comes from
    the checkpoint, and the tools it still needs (redeploy, promote) work from main."""
    settings, docs = state_docs(root)
    from opsagent_agent.state import RUNS, RunLog  # noqa: PLC0415

    rec = RunLog(docs[RUNS]).waiting(thread_id=thread)
    if rec is None:
        raise SetupError(f"thread {thread} is not waiting for an approval")
    kind = str(rec.get("kind") or "qa")
    if kind == "design":
        raise SetupError("a parked design run cannot be resumed; run the design again")
    settings = load_settings(root)
    no_input = decision is not None
    from opsagent_agent.runtime import open_change_session, open_runtime  # noqa: PLC0415

    outcome = ChangeOutcome(run_id=thread, answer="")

    def go(rt: Any) -> str:
        for note in rt.notes:
            typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
        return run_turn(
            rt,
            None,
            thread,
            settings,
            no_input,
            run_id=thread,
            trigger="approval",
            park=no_input,
            decision=decision,
        )

    if kind != "change":
        with open_runtime(settings, root) as rt:
            outcome.answer = go(rt)
        return outcome
    with (
        open_change_session(settings, root, thread, issue=rec.get("issue")) as session,
        open_runtime(settings, root, change=session) as rt,
    ):
        outcome.teardown = session.ctx.teardown_notes
        outcome.answer = go(rt)
        outcome.opened = list(session.ctx.opened)
        outcome.dispatched = list(session.ctx.dispatched)
    return outcome


def change_failed(exc: Exception) -> bool:
    """True for errors the user fixes by setup (printed as one line)."""
    from opsagent_tools import SandboxError, WorkspaceError  # noqa: PLC0415

    return _setup_error(exc) or isinstance(exc, SandboxError | WorkspaceError)


def change(
    request: Annotated[str, typer.Argument(help="The change to make, in plain words.")],
    no_input: AutoReject = False,
    keep: KeepOpt = False,
    no_pr: NoPrOpt = False,
    base: BaseOpt = None,
) -> None:
    """Make a change through the change flow: author the Bicep in a sandbox, verify it
    (build, lint, policy, what-if, sandbox deploy, smoke test) and open a pull request that
    auto-merges and deploys to dev, then test (prd waits for one approval)."""
    root = Path(os.getcwd())
    try:
        out = run_change(root, request, no_input=no_input, keep=keep, no_pr=no_pr, base=base)
    except Exception as exc:
        if change_failed(exc):
            fail(exc)
        raise
    typer.echo(out.answer)
    if out.dry_run_body:
        typer.secho("\n--- pull request (dry run, not opened) ---", fg=typer.colors.GREEN)
        typer.echo(out.dry_run_body)
    for url in out.opened:
        typer.secho(f"pull request: {url}", fg=typer.colors.GREEN, err=True)
    for note in out.teardown:
        typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
    typer.secho(f"run: {out.run_id}", fg=typer.colors.BRIGHT_BLACK, err=True)


WorkloadOpt = Annotated[
    str | None,
    typer.Option("--workload", "-w", help="Workload name (2 to 8 letters); revises its design."),
]


def _reply(answer: str) -> str | None:
    typer.echo(answer)
    typer.secho(
        "Answer the agent, or press Enter to stop without a design PR.",
        fg=typer.colors.BRIGHT_BLACK,
    )
    text = typer.prompt("you", default="", show_default=False, prompt_suffix="> ").strip()
    return text or None


def design_request(request: str, workload: str | None, *, no_input: bool) -> str:
    text = request.strip()
    if workload:
        text = f"Workload name: {workload.strip().lower()}. {text}"
    if no_input:
        text += "\n\nThis run is not interactive: make assumptions instead of asking."
    return text


def design(  # noqa: PLR0917 - typer command options
    request: Annotated[str, typer.Argument(help="The workload you need, in plain words.")],
    workload: WorkloadOpt = None,
    no_input: AutoReject = False,
    keep: KeepOpt = False,
    no_pr: NoPrOpt = False,
    base: BaseOpt = None,
) -> None:
    """Design a workload (M6): the agent asks what it needs to know, proposes an architecture
    that follows the Cloud Adoption Framework and the Well-Architected Framework, priced
    against the landing zone budgets, and opens a design pull request
    (workloads/<name>/design/). Merging it approves the design; nothing is deployed."""
    root = Path(os.getcwd())
    text = design_request(request, workload, no_input=no_input)
    try:
        out = run_change(
            root,
            text,
            no_input=no_input,
            keep=keep,
            no_pr=no_pr,
            base=base,
            design=True,
            follow_up=None if no_input else _reply,
        )
    except Exception as exc:
        if change_failed(exc):
            fail(exc)
        raise
    if out.opened or no_input:
        typer.echo(out.answer)
    if out.dry_run_body:
        typer.secho("\n--- design pull request (dry run, not opened) ---", fg=typer.colors.GREEN)
        typer.echo(out.dry_run_body)
    for url in out.opened:
        typer.secho(f"design pull request: {url}", fg=typer.colors.GREEN, err=True)
    typer.secho(f"run: {out.run_id}", fg=typer.colors.BRIGHT_BLACK, err=True)


# --- run state: pause flag, run records, parked runs (M10 slice 1) ---------------------------

runs_app = typer.Typer(help="Runs the agent recorded, and runs waiting for an approval.")


def state_docs(root: Path) -> tuple[Settings, Any]:
    """Settings and the registry/run/control containers, without starting the agent (no
    Foundry or OPA needed): Cosmos DB when OPSAGENT_COSMOS_ENDPOINT is set, else files."""
    load_local_env(root)
    settings = Settings()
    from opsagent_agent.state import open_docs  # noqa: PLC0415

    return settings, open_docs(settings, root)


def _who(settings: Settings) -> str:
    return os.environ.get("USERNAME") or os.environ.get("USER") or settings.requester


def pause(
    reason: Annotated[str, typer.Argument(help="Why, shown to every run that stops.")],
) -> None:
    """Pause the agent (kill switch): jobs refuse to start and running agents stop at their
    next model or tool call (within about 30 seconds). With OPSAGENT_COSMOS_ENDPOINT set
    this also pauses the jobs in Azure. `opsagent resume` undoes it."""
    root = Path(os.getcwd())
    try:
        settings, docs = state_docs(root)
        from opsagent_agent.state import CONTROL, PauseFlag  # noqa: PLC0415

        PauseFlag(docs[CONTROL]).pause(reason, _who(settings))
    except Exception as exc:
        fail(exc)
    where = "Cosmos DB" if settings.cosmos_endpoint else str(root / settings.state_dir)
    typer.secho(f"paused ({where}). Undo with: opsagent resume", fg=typer.colors.YELLOW)


def resume() -> None:
    """Clear the pause flag set by `opsagent pause`."""
    root = Path(os.getcwd())
    try:
        settings, docs = state_docs(root)
        from opsagent_agent.state import CONTROL, PauseFlag  # noqa: PLC0415

        flag = PauseFlag(docs[CONTROL])
        was = flag.state(fresh=True)
        flag.resume(_who(settings))
    except Exception as exc:
        fail(exc)
    typer.echo("resumed" if was else "was not paused")


@runs_app.command("list")
def list_runs(
    thread: ThreadOpt = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="How many.")] = 20,
) -> None:
    """Recent runs, newest first: status, trigger, thread, cost and the transcript."""
    root = Path(os.getcwd())
    try:
        _, docs = state_docs(root)
        from opsagent_agent.state import CONTROL, RUNS, PauseFlag, RunLog  # noqa: PLC0415

        paused = PauseFlag(docs[CONTROL]).state(fresh=True)
        records = RunLog(docs[RUNS]).recent(limit, thread)
    except Exception as exc:
        fail(exc)
    if paused:
        from opsagent_agent.state import pause_text  # noqa: PLC0415

        typer.secho(pause_text(paused), fg=typer.colors.YELLOW)
    for r in records:
        typer.echo(
            f"{r.get('started_at')}  {r.get('status')!s:8}  {r.get('trigger')!s:12}  "
            f"{r.get('thread_id')}  {float(r.get('cost') or 0):.2f} CAD  {r.get('id')}"
        )
        if r.get("status") in {"failed", "stopped"} and r.get("error"):
            typer.secho(f"    {str(r['error'])[:200]}", fg=typer.colors.RED)
        if r.get("transcript"):
            typer.secho(f"    {r['transcript']}", fg=typer.colors.BRIGHT_BLACK)
    if not records:
        typer.echo("no runs recorded")


@runs_app.command("continue")
def continue_run(
    thread: Annotated[str, typer.Argument(help="The thread waiting for an approval.")],
) -> None:
    """Answer the approvals a parked run (`--park`) is waiting on, then let it finish."""
    root = Path(os.getcwd())
    try:
        out = resume_run(root, thread, decision=None)
    except Exception as exc:
        if change_failed(exc):
            fail(exc)
        raise
    typer.echo(out.answer)
    for url in out.opened:
        typer.secho(f"pull request: {url}", fg=typer.colors.GREEN, err=True)
