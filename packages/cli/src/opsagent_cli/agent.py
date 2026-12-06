"""``opsagent ask`` and ``opsagent chat``: run the agent in this process (local-first).

Approvals: when OPA requires one (prod), or a tool is on the always-ask list, the run
pauses and the CLI asks you. Runs and their checkpoints live in Postgres, so
``--thread`` continues an earlier conversation.
"""

import json
import os
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, NoReturn, cast

import typer
from dotenv import load_dotenv
from langgraph.types import Command
from psycopg_pool import PoolTimeout

from opsagent_agent.models import ModelConfigError
from opsagent_agent.runtime import open_runtime
from opsagent_core import Settings

ThreadOpt = Annotated[
    str | None, typer.Option("--thread", "-t", help="Continue this conversation.")
]
AutoReject = Annotated[
    bool, typer.Option("--no-input", help="Reject approvals instead of asking (scripts).")
]


# Setup problems the user fixes by configuration: one line, no traceback.
CLEAN_ERRORS = (ModelConfigError, PoolTimeout)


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


def run_turn(rt: Any, text: str, thread_id: str, settings: Settings, no_input: bool) -> str:
    run_id = str(uuid.uuid4())
    config: dict[str, Any] = {
        "configurable": {"thread_id": thread_id},
        "metadata": {"run_id": run_id, "trigger": "chat", "requester": settings.requester},
        "callbacks": list(rt.tracer.callbacks(run_id, {"thread": thread_id})),
        "recursion_limit": 150,
    }
    payload: Any = {"messages": [{"role": "user", "content": text}]}
    while True:
        for update in rt.graph.stream(payload, config, stream_mode="updates"):
            _print_update(cast(Mapping[str, Any], update))
        state = rt.graph.get_state(config)
        if not state.interrupts:
            break
        payload = Command(resume={i.id: answer_for(i.value, no_input) for i in state.interrupts})
    messages = cast(list[Any], state.values.get("messages") or [])
    last: Any = messages[-1] if messages else None
    answer = str(getattr(last, "text", "") or last.content) if last is not None else ""
    url = rt.tracer.trace_url(run_id)
    return answer + (f"\n\ntrace: {url}" if url else "")


def _fail(exc: Exception) -> NoReturn:
    typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1) from exc


def _open(root: Path) -> tuple[Settings, Any]:
    load_local_env(root)
    settings = Settings()
    return settings, open_runtime(settings, root)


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
    except CLEAN_ERRORS as exc:
        _fail(exc)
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
    except CLEAN_ERRORS as exc:
        _fail(exc)
