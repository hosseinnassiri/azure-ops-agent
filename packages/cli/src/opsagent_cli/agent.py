"""``opsagent ask``, ``opsagent chat`` and ``opsagent change``: run the agent in this process
(local-first). ``change`` gives the agent a worktree, a Docker code sandbox and the change
tools, so it can author, verify and open a pull request (M3).

Approvals: when OPA requires one (prd), or a tool is on the always-ask list, the run
pauses and the CLI asks you. Runs and their checkpoints live in Postgres, so
``--thread`` continues an earlier conversation.
"""

import json
import os
import secrets
import uuid
from collections.abc import Callable, Mapping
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

    return isinstance(exc, ModelConfigError | PoolTimeout | BudgetExceededError)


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


def answer_for(value: Any, no_input: bool) -> Any:
    """Resume value for one interrupt: OPA approvals and deepagents' always-ask tools."""
    data = cast(Mapping[str, Any], value if isinstance(value, Mapping) else {"request": value})
    ok, reason = _ask_approval(data, no_input)
    if "action_requests" in data:  # deepagents HumanInTheLoopMiddleware
        n = len(cast(list[Any], data["action_requests"]))
        decision = {"type": "approve"} if ok else {"type": "reject", "message": reason}
        return {"decisions": [decision] * n}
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


def run_turn(
    rt: Any,
    text: str,
    thread_id: str,
    settings: Settings,
    no_input: bool,
    *,
    run_id: str | None = None,
    trigger: str = "chat",
) -> str:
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
    payload: Any = {"messages": [{"role": "user", "content": text}]}
    while True:
        for update in rt.graph.stream(payload, config, stream_mode="updates"):
            _print_update(cast(Mapping[str, Any], update))
        state = rt.graph.get_state(config)
        if not state.interrupts:
            break
        from langgraph.types import Command  # noqa: PLC0415

        payload = Command(resume={i.id: answer_for(i.value, no_input) for i in state.interrupts})
    messages = cast(list[Any], state.values.get("messages") or [])
    last: Any = messages[-1] if messages else None
    answer = str(getattr(last, "text", "") or last.content) if last is not None else ""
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
) -> None:
    """Ask the agent one question and print the answer."""
    root = Path(os.getcwd())
    thread_id = thread or str(uuid.uuid4())
    try:
        settings, cm = _open(root)
        with cm as rt:
            for note in rt.notes:
                typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
            typer.echo(run_turn(rt, question, thread_id, settings, no_input))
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
